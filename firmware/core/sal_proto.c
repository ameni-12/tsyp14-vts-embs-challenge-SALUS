#include "sal_proto.h"

#include <string.h>

#define COUNTER_PAGE 0x10000u /* the wire carries 16 counter bits */
#define TRIP_PAGE 0x100u      /* the wire carries 8 trip bits */
#define PAGES_AHEAD 8u        /* counter pages searched on a known trip */
#define PAGES_AHEAD_UNSYNCED 2u

uint16_t sal_crc16(const uint8_t *data, size_t len)
{
    uint16_t crc = 0xFFFF; /* CRC-16/CCITT-FALSE */
    for (size_t i = 0; i < len; i++) {
        crc ^= (uint16_t)((uint16_t)data[i] << 8);
        for (int bit = 0; bit < 8; bit++) {
            const uint16_t poly = (crc & 0x8000) ? 0x1021 : 0;
            crc = (uint16_t)((uint16_t)(crc << 1) ^ poly);
        }
    }
    return crc;
}

static void make_tag(const sal_cmac_t *mac, uint16_t can_id, const uint8_t *payload,
                     uint16_t trip, uint32_t counter, uint8_t tag[SAL_TAG_LEN])
{
    uint8_t msg[2 + SAL_PAYLOAD_LEN + 2 + 3];
    uint8_t full[SAL_BLOCK];
    msg[0] = (uint8_t)(can_id >> 8);
    msg[1] = (uint8_t)can_id;
    memcpy(msg + 2, payload, SAL_PAYLOAD_LEN);
    msg[9] = (uint8_t)(trip >> 8);
    msg[10] = (uint8_t)trip;
    msg[11] = (uint8_t)(counter >> 16);
    msg[12] = (uint8_t)(counter >> 8);
    msg[13] = (uint8_t)counter;
    sal_cmac(mac, msg, sizeof msg, full);
    memcpy(tag, full, SAL_TAG_LEN);
}

static uint16_t frame_crc(uint16_t can_id, const uint8_t *payload, const uint8_t *trailer)
{
    uint8_t covered[2 + SAL_PAYLOAD_LEN + 3];
    covered[0] = (uint8_t)(can_id >> 8);
    covered[1] = (uint8_t)can_id;
    memcpy(covered + 2, payload, SAL_PAYLOAD_LEN);
    memcpy(covered + 9, trailer, 3);
    return sal_crc16(covered, sizeof covered);
}

bool sal_seal(const sal_cmac_t *mac, sal_sender_t *tx, const uint8_t payload[SAL_PAYLOAD_LEN],
              uint8_t frame[SAL_FRAME_LEN])
{
    if (tx->counter >= SAL_MAX_COUNTER) {
        return false; /* restart the sender with a new trip */
    }
    tx->counter++;
    memcpy(frame, payload, SAL_PAYLOAD_LEN);
    frame[9] = (uint8_t)tx->counter;
    frame[10] = (uint8_t)tx->trip;
    frame[11] = (uint8_t)(tx->counter >> 8);
    const uint16_t crc = frame_crc(tx->can_id, payload, frame + 9);
    frame[7] = (uint8_t)(crc >> 8);
    frame[8] = (uint8_t)crc;
    make_tag(mac, tx->can_id, payload, tx->trip, tx->counter, frame + 12);
    return true;
}

void sal_receiver_resume(sal_receiver_t *rx, uint16_t can_id, uint16_t trip)
{
    rx->can_id = can_id;
    rx->last_trip = trip;
    rx->last_counter = SAL_MAX_COUNTER;
}

static bool tag_matches(const sal_cmac_t *mac, const sal_receiver_t *rx, const uint8_t *frame,
                        uint32_t trip, uint32_t counter)
{
    uint8_t tag[SAL_TAG_LEN];
    make_tag(mac, rx->can_id, frame, (uint16_t)trip, counter, tag);
    return sal_equal(tag, frame + 12, SAL_TAG_LEN);
}

static bool accept(sal_receiver_t *rx, uint32_t trip, uint32_t counter, bool *new_trip)
{
    if (new_trip != NULL) {
        *new_trip = trip != rx->last_trip;
    }
    rx->last_trip = (uint16_t)trip;
    rx->last_counter = counter;
    return true;
}

/* Try the freshness values ahead of the last one that the wire bytes could stand for,
 * nearest first. */
static bool open_ahead(const sal_cmac_t *mac, sal_receiver_t *rx, const uint8_t *frame,
                       uint32_t trip_lo, uint32_t counter_lo16, bool *new_trip)
{
    const uint32_t last_trip = rx->last_trip;
    const uint32_t last_counter = rx->last_counter;
    if (last_trip != 0 && trip_lo == (last_trip & 0xFF)) {
        const uint32_t base = (last_counter & ~0xFFFFu) | counter_lo16;
        for (uint32_t page = 0; page <= PAGES_AHEAD; page++) {
            const uint32_t counter = base + page * COUNTER_PAGE;
            if (counter > last_counter && counter <= SAL_MAX_COUNTER &&
                tag_matches(mac, rx, frame, last_trip, counter)) {
                return accept(rx, last_trip, counter, new_trip);
            }
        }
    }
    if (last_trip != 0) {
        uint32_t trip = (last_trip & ~0xFFu) | trip_lo;
        if (trip <= last_trip) {
            trip += TRIP_PAGE;
        }
        if (trip > SAL_MAX_TRIP) {
            return false;
        }
        for (uint32_t page = 0; page <= PAGES_AHEAD; page++) {
            const uint32_t counter = counter_lo16 + page * COUNTER_PAGE;
            if (counter > 0 && tag_matches(mac, rx, frame, trip, counter)) {
                return accept(rx, trip, counter, new_trip);
            }
        }
        return false;
    }
    /* Never synchronised: the high trip byte is unknown, so every value of it is tried. */
    for (uint32_t trip = trip_lo; trip <= SAL_MAX_TRIP; trip += TRIP_PAGE) {
        for (uint32_t page = 0; trip > 0 && page < PAGES_AHEAD_UNSYNCED; page++) {
            const uint32_t counter = counter_lo16 + page * COUNTER_PAGE;
            if (counter > 0 && tag_matches(mac, rx, frame, trip, counter)) {
                return accept(rx, trip, counter, new_trip);
            }
        }
    }
    return false;
}

/* Values at or behind the last one, checked only to report a replay as stale instead of as a
 * bad tag. The search is bounded; either way the frame is rejected. */
static bool is_behind(const sal_cmac_t *mac, const sal_receiver_t *rx, const uint8_t *frame,
                      uint32_t trip_lo, uint32_t counter_lo16)
{
    const uint32_t last_trip = rx->last_trip;
    const uint32_t last_counter = rx->last_counter;
    bool behind = false;
    if (trip_lo == (last_trip & 0xFF)) {
        const uint32_t last_page = last_counter >> 16;
        const uint32_t pages[6] = {0, 1, 2, last_page, last_page - 1, last_page - 2};
        for (size_t i = 0; i < 6; i++) {
            const bool repeat = i >= 3 && pages[i] <= 2;
            const bool negative = (i == 4 && last_page < 1) || (i == 5 && last_page < 2);
            const uint32_t counter = counter_lo16 + pages[i] * COUNTER_PAGE;
            if (!repeat && !negative && counter <= last_counter) {
                behind |= tag_matches(mac, rx, frame, last_trip, counter);
            }
        }
    }
    uint32_t earlier = (last_trip & ~0xFFu) | trip_lo;
    if (earlier >= last_trip) {
        if (earlier < TRIP_PAGE) {
            return behind;
        }
        earlier -= TRIP_PAGE;
    }
    if (earlier > 0) {
        for (uint32_t page = 0; page < 2; page++) {
            behind |= tag_matches(mac, rx, frame, earlier, counter_lo16 + page * COUNTER_PAGE);
        }
    }
    return behind;
}

sal_open_t sal_open(const sal_cmac_t *mac, sal_receiver_t *rx, const uint8_t *frame, size_t len,
                    uint8_t payload[SAL_PAYLOAD_LEN], bool *new_trip)
{
    if (new_trip != NULL) {
        *new_trip = false;
    }
    if (len != SAL_FRAME_LEN) {
        return SAL_REJECT_LENGTH;
    }
    const uint16_t crc = (uint16_t)(((uint16_t)frame[7] << 8) | frame[8]);
    if (crc != frame_crc(rx->can_id, frame, frame + 9)) {
        return SAL_REJECT_CRC;
    }
    const uint32_t trip_lo = frame[10];
    const uint32_t counter_lo16 = ((uint32_t)frame[11] << 8) | frame[9];
    if (open_ahead(mac, rx, frame, trip_lo, counter_lo16, new_trip)) {
        memcpy(payload, frame, SAL_PAYLOAD_LEN);
        return SAL_OPEN_OK;
    }
    return is_behind(mac, rx, frame, trip_lo, counter_lo16) ? SAL_REJECT_STALE : SAL_REJECT_TAG;
}

uint32_t sal_permit(const sal_cmac_t *mac, uint32_t nonce, uint8_t request_type,
                    uint8_t decel_limit_dms2, uint8_t accel_inhibit)
{
    uint8_t msg[13] = {'p', 'e', 'r', 'm', 'i', 't'};
    uint8_t full[SAL_BLOCK];
    msg[6] = (uint8_t)(nonce >> 24);
    msg[7] = (uint8_t)(nonce >> 16);
    msg[8] = (uint8_t)(nonce >> 8);
    msg[9] = (uint8_t)nonce;
    msg[10] = request_type;
    msg[11] = decel_limit_dms2;
    msg[12] = accel_inhibit;
    sal_cmac(mac, msg, sizeof msg, full);
    return ((uint32_t)full[0] << 24) | ((uint32_t)full[1] << 16) | ((uint32_t)full[2] << 8) |
           full[3];
}

bool sal_permit_ok(const sal_cmac_t *mac, uint32_t permit, uint32_t nonce, uint8_t request_type,
                   uint8_t decel_limit_dms2, uint8_t accel_inhibit)
{
    const uint32_t want = sal_permit(mac, nonce, request_type, decel_limit_dms2, accel_inhibit);
    const uint8_t a[4] = {(uint8_t)(want >> 24), (uint8_t)(want >> 16), (uint8_t)(want >> 8),
                          (uint8_t)want};
    const uint8_t b[4] = {(uint8_t)(permit >> 24), (uint8_t)(permit >> 16),
                          (uint8_t)(permit >> 8), (uint8_t)permit};
    return sal_equal(a, b, 4);
}
