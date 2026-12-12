#include "sal_ecu.h"

#include <string.h>

enum { REQUEST_NONE = 0, REQUEST_MRM_STOP = 1 };

void sal_ecu_init(sal_ecu_t *ecu, const sal_cmac_t *mac, uint16_t ack_trip,
                  uint32_t (*random32)(void *), void *random_ctx)
{
    memset(ecu, 0, sizeof *ecu);
    ecu->mac = mac;
    ecu->random32 = random32;
    ecu->random_ctx = random_ctx;
    ecu->status_rx.can_id = SAL_ID_DMS_STATUS;
    ecu->request_rx.can_id = SAL_ID_MRM_REQUEST;
    ecu->ack_tx.can_id = SAL_ID_MRM_ACK;
    ecu->ack_tx.trip = ack_trip;
    ecu->previous_state = -1;
}

/* --- outputs ------------------------------------------------------------------------------ */

static bool stopping(const sal_ecu_t *ecu)
{
    return ecu->mrm_status == SAL_MRM_DECELERATING || ecu->mrm_status == SAL_MRM_STOPPED;
}

bool sal_ecu_stop_active(const sal_ecu_t *ecu)
{
    return stopping(ecu);
}

uint8_t sal_ecu_decel_dms2(const sal_ecu_t *ecu)
{
    if (!stopping(ecu)) {
        return 0;
    }
    /* The ECU's own cap, whatever the request said. */
    return ecu->decel_dms2 < SAL_DECEL_CAP_DMS2 ? ecu->decel_dms2 : SAL_DECEL_CAP_DMS2;
}

static bool seal_ack(sal_ecu_t *ecu, uint8_t status, uint8_t reason, uint32_t nonce,
                     uint8_t out[SAL_FRAME_LEN])
{
    const uint8_t payload[SAL_PAYLOAD_LEN] = {
        status, reason, ecu->mrm_status,
        (uint8_t)(nonce >> 24), (uint8_t)(nonce >> 16), (uint8_t)(nonce >> 8), (uint8_t)nonce};
    if (!sal_seal(ecu->mac, &ecu->ack_tx, payload, out)) {
        ecu->ack_exhausted = true;
        return false;
    }
    return true;
}

/* An answer sent at once; the 10 Hz repeat then waits one full period. */
static bool ack(sal_ecu_t *ecu, sal_ms_t now, uint8_t status, uint8_t reason, uint32_t nonce,
                uint8_t out[SAL_FRAME_LEN])
{
    ecu->next_ack = now + SAL_ACK_PERIOD_MS;
    return seal_ack(ecu, status, reason, nonce, out);
}

static bool verdict(sal_ecu_t *ecu, sal_ms_t now, uint8_t status, uint8_t reason, uint32_t nonce,
                    uint8_t out[SAL_FRAME_LEN])
{
    ecu->counts[reason]++;
    return ack(ecu, now, status, reason, nonce, out);
}

static uint8_t progress_reason(const sal_ecu_t *ecu)
{
    return ecu->dms_lost ? SAL_REASON_DMS_LOST : SAL_REASON_OK;
}

/* --- the warning sequence: ALERT then VERIFICATION, timed on the ECU's clock -------------- */

static void sequence_reset(sal_ecu_t *ecu)
{
    ecu->has_alert_start = ecu->has_alert_ms = false;
    ecu->has_verification_start = ecu->has_verification_ms = false;
}

static void sequence_observe(sal_ecu_t *ecu, int previous, int state, sal_ms_t now)
{
    if (state == SAL_STATE_ALERT) {
        if (previous != SAL_STATE_ALERT) {
            sequence_reset(ecu);
            ecu->has_alert_start = true;
            ecu->alert_start = now;
        }
    } else if (state == SAL_STATE_VERIFICATION) {
        if (previous == SAL_STATE_ALERT && ecu->has_alert_start) {
            ecu->has_alert_ms = true;
            ecu->alert_ms = now - ecu->alert_start;
            ecu->has_verification_start = true;
            ecu->verification_start = now;
        } else if (previous != SAL_STATE_VERIFICATION) {
            sequence_reset(ecu); /* verification without the alert before it */
        }
    } else if (state == SAL_STATE_MRM_REQUESTED &&
               (previous == SAL_STATE_VERIFICATION || previous == SAL_STATE_MRM_REQUESTED)) {
        /* Freeze the verification time: statuses sent after it must not pad it out. */
        if (ecu->has_verification_start && !ecu->has_verification_ms) {
            ecu->has_verification_ms = true;
            ecu->verification_ms = now - ecu->verification_start;
        }
    } else {
        sequence_reset(ecu);
    }
}

static bool sequence_observed(const sal_ecu_t *ecu, sal_ms_t now)
{
    if (!ecu->has_alert_ms || !ecu->has_verification_start) {
        return false;
    }
    const sal_ms_t verification =
        ecu->has_verification_ms ? ecu->verification_ms : now - ecu->verification_start;
    return ecu->alert_ms >= SAL_ALERT_MS - SAL_SEQUENCE_TOLERANCE_MS &&
           verification >= SAL_VERIFICATION_MS - SAL_SEQUENCE_TOLERANCE_MS;
}

/* --- has the driver braked, steered, pressed further on the accelerator or cancelled? ----- */

static void driver_observe(sal_ecu_t *ecu, sal_ms_t now, uint8_t accel_pct, uint8_t brake_pct,
                           int16_t steering_ddeg, bool cancel)
{
    if (ecu->history_n == SAL_DRIVER_HISTORY) { /* fed too fast: forget the oldest sample */
        ecu->history_head = (uint16_t)((ecu->history_head + 1) % SAL_DRIVER_HISTORY);
        ecu->history_n--;
    }
    const uint16_t slot = (uint16_t)((ecu->history_head + ecu->history_n) % SAL_DRIVER_HISTORY);
    ecu->history[slot].t = now;
    ecu->history[slot].accel_pct = accel_pct;
    ecu->history[slot].steering_ddeg = steering_ddeg;
    ecu->history_n++;
    while (ecu->history[ecu->history_head].t < now - SAL_DRIVER_WINDOW_MS) {
        ecu->history_head = (uint16_t)((ecu->history_head + 1) % SAL_DRIVER_HISTORY);
        ecu->history_n--;
    }
    int accel_min = 255, steering_min = INT16_MAX, steering_max = INT16_MIN;
    for (uint16_t i = 0; i < ecu->history_n; i++) {
        const uint16_t at = (uint16_t)((ecu->history_head + i) % SAL_DRIVER_HISTORY);
        const int accel = ecu->history[at].accel_pct;
        const int steering = ecu->history[at].steering_ddeg;
        accel_min = accel < accel_min ? accel : accel_min;
        steering_min = steering < steering_min ? steering : steering_min;
        steering_max = steering > steering_max ? steering : steering_max;
    }
    /* A pedal held steady or released is not counted: a slumped driver's foot does both. */
    if (cancel || brake_pct >= SAL_BRAKE_INPUT_PCT ||
        accel_pct - accel_min >= SAL_ACCEL_RISE_INPUT_PCT ||
        steering_max - steering_min >= SAL_STEERING_INPUT_DDEG) {
        ecu->has_last_input = true;
        ecu->last_input = now;
    }
}

static bool driver_active(const sal_ecu_t *ecu, sal_ms_t now)
{
    return ecu->has_last_input && now - ecu->last_input <= SAL_DRIVER_WINDOW_MS;
}

/* --- refusals that show a faulty DMS count towards distrust ------------------------------- */

static void prune_failures(sal_ecu_t *ecu, sal_ms_t now)
{
    while (ecu->failure_n > 0 && now - ecu->failures[0] > SAL_FAILURE_WINDOW_MS) {
        memmove(ecu->failures, ecu->failures + 1, (SAL_MAX_FAILURES - 1) * sizeof ecu->failures[0]);
        ecu->failure_n--;
    }
}

uint8_t sal_ecu_failure_count(sal_ecu_t *ecu, sal_ms_t now)
{
    prune_failures(ecu, now);
    return ecu->failure_n;
}

/* Only a request that passed the tag and freshness checks can count: it came from a key
 * holder. Forged and replayed frames never count, otherwise anyone on the bus could switch
 * the safety function off with three bad frames. */
static bool refuse(sal_ecu_t *ecu, sal_ms_t now, uint8_t reason, uint8_t out[SAL_FRAME_LEN])
{
    const bool counted = reason == SAL_REASON_BAD_PERMIT || reason == SAL_REASON_NONCE_EXPIRED ||
                         reason == SAL_REASON_SEQUENCE_NOT_OBSERVED ||
                         reason == SAL_REASON_DECEL_LIMIT;
    if (counted) {
        prune_failures(ecu, now);
        if (ecu->failure_n < SAL_MAX_FAILURES) {
            ecu->failures[ecu->failure_n++] = now;
        }
        prune_failures(ecu, now);
        if (ecu->failure_n >= SAL_MAX_FAILURES) {
            ecu->distrusted = true;
            ecu->has_nonce = false;
        }
    }
    return verdict(ecu, now, ecu->distrusted ? SAL_ACK_DISTRUSTED : SAL_ACK_REJECTED, reason, 0,
                   out);
}

/* --- 0x1A0 status ------------------------------------------------------------------------- */

static bool on_status(sal_ecu_t *ecu, sal_ms_t now, const uint8_t *data, size_t len,
                      uint8_t out[SAL_FRAME_LEN])
{
    uint8_t payload[SAL_PAYLOAD_LEN];
    bool new_trip = false;
    const sal_open_t opened = sal_open(ecu->mac, &ecu->status_rx, data, len, payload, &new_trip);
    if (opened != SAL_OPEN_OK) {
        /* Anyone can forge one: no answer, no penalty. */
        ecu->counts[opened == SAL_REJECT_STALE ? SAL_COUNT_STATUS_STALE
                                               : SAL_COUNT_STATUS_BAD_TAG]++;
        return false;
    }
    ecu->rx_trip_changed |= new_trip;
    const int state = payload[0];
    if (state > SAL_STATE_OVERRIDE || payload[1] > 100) {
        /* Authentic but not a status this ECU knows: no evidence of anything. */
        ecu->counts[SAL_COUNT_STATUS_MALFORMED]++;
        sequence_reset(ecu);
        ecu->previous_state = -1;
        ecu->has_nonce = false;
        return false;
    }
    ecu->has_last_status = true;
    ecu->last_status = now;
    ecu->dms_lost = false;
    const int previous = ecu->previous_state;
    ecu->previous_state = state;
    sequence_observe(ecu, previous, state, now);
    if (state != SAL_STATE_VERIFICATION && state != SAL_STATE_MRM_REQUESTED) {
        ecu->has_nonce = false; /* the event ended without a request: revoke the nonce */
    }
    const bool entered_verification =
        state == SAL_STATE_VERIFICATION && previous != SAL_STATE_VERIFICATION;
    if (!entered_verification || stopping(ecu)) {
        return false;
    }
    if (ecu->distrusted) {
        return ack(ecu, now, SAL_ACK_DISTRUSTED, SAL_REASON_DISTRUSTED, 0, out);
    }
    do { /* 1..2^32-1: 0 means "no nonce" on the wire */
        ecu->nonce = ecu->random32(ecu->random_ctx);
    } while (ecu->nonce == 0);
    ecu->has_nonce = true;
    ecu->nonce_expiry = now + SAL_NONCE_LIFETIME_MS;
    ecu->has_answered = false;
    return ack(ecu, now, SAL_ACK_NONCE_ISSUED, SAL_REASON_OK, ecu->nonce, out);
}

/* --- 0x0F0 request ------------------------------------------------------------------------ */

/* The checks on an authentic request, in order. Returns OK and the nonce it used up. */
static uint8_t judge(sal_ecu_t *ecu, sal_ms_t now, const uint8_t *request, uint32_t *used_nonce)
{
    const uint8_t decel = request[1];
    const uint32_t permit = ((uint32_t)request[3] << 24) | ((uint32_t)request[4] << 16) |
                            ((uint32_t)request[5] << 8) | request[6];
    if (!sequence_observed(ecu, now)) {
        return SAL_REASON_SEQUENCE_NOT_OBSERVED;
    }
    if (!ecu->has_nonce || now > ecu->nonce_expiry) {
        ecu->has_nonce = false;
        return SAL_REASON_NONCE_EXPIRED;
    }
    const uint32_t nonce = ecu->nonce;
    ecu->has_nonce = false; /* single use, whatever the outcome */
    if (!sal_permit_ok(ecu->mac, permit, nonce, request[0], decel, request[2])) {
        return SAL_REASON_BAD_PERMIT;
    }
    if (decel < 1 || decel > SAL_DECEL_CAP_DMS2) {
        return SAL_REASON_DECEL_LIMIT;
    }
    if (driver_active(ecu, now)) {
        return SAL_REASON_DRIVER_INPUT;
    }
    *used_nonce = nonce;
    return SAL_REASON_OK;
}

static void remember_answer(sal_ecu_t *ecu, const uint8_t *request, uint8_t status,
                            uint8_t reason, uint32_t nonce)
{
    ecu->has_answered = true;
    memcpy(ecu->answered_request, request, SAL_PAYLOAD_LEN);
    ecu->answered_status = status;
    ecu->answered_reason = reason;
    ecu->answered_nonce = nonce;
}

static bool on_request(sal_ecu_t *ecu, sal_ms_t now, const uint8_t *data, size_t len,
                       uint8_t out[SAL_FRAME_LEN])
{
    uint8_t request[SAL_PAYLOAD_LEN];
    bool new_trip = false;
    if (ecu->distrusted) {
        return verdict(ecu, now, SAL_ACK_DISTRUSTED, SAL_REASON_DISTRUSTED, 0, out);
    }
    const sal_open_t opened = sal_open(ecu->mac, &ecu->request_rx, data, len, request, &new_trip);
    if (opened != SAL_OPEN_OK) {
        return verdict(ecu, now, SAL_ACK_REJECTED,
                       opened == SAL_REJECT_STALE ? SAL_REASON_STALE : SAL_REASON_BAD_TAG, 0, out);
    }
    /* From here on the frame is authentic and fresh: it came from a holder of the key. */
    ecu->rx_trip_changed |= new_trip;
    if (request[0] != REQUEST_MRM_STOP || request[2] > 1) {
        return refuse(ecu, now, SAL_REASON_BAD_PERMIT, out);
    }
    if (ecu->has_answered && sal_equal(request, ecu->answered_request, SAL_PAYLOAD_LEN)) {
        /* The DMS repeats until it hears the answer: say the same again, change nothing. */
        return ack(ecu, now, ecu->answered_status, ecu->answered_reason, ecu->answered_nonce, out);
    }
    uint32_t nonce = 0;
    const uint8_t reason = judge(ecu, now, request, &nonce);
    if (reason != SAL_REASON_OK) {
        remember_answer(ecu, request, SAL_ACK_REJECTED, reason, 0);
        return refuse(ecu, now, reason, out);
    }
    ecu->mrm_status = SAL_MRM_DECELERATING;
    ecu->decel_dms2 = request[1];
    ecu->accepted_nonce = nonce;
    sequence_reset(ecu); /* the next stop needs a warning of its own */
    remember_answer(ecu, request, SAL_ACK_ACCEPTED, SAL_REASON_OK, nonce);
    return verdict(ecu, now, SAL_ACK_ACCEPTED, SAL_REASON_OK, nonce, out);
}

/* --- inputs ------------------------------------------------------------------------------- */

bool sal_ecu_on_frame(sal_ecu_t *ecu, sal_ms_t now, uint16_t can_id, const uint8_t *data,
                      size_t len, uint8_t out[SAL_FRAME_LEN])
{
    if (can_id == SAL_ID_DMS_STATUS) {
        return on_status(ecu, now, data, len, out);
    }
    if (can_id == SAL_ID_MRM_REQUEST) {
        return on_request(ecu, now, data, len, out);
    }
    return false;
}

bool sal_ecu_on_vehicle(sal_ecu_t *ecu, sal_ms_t now, uint16_t speed_ckmh, uint8_t accel_pct,
                        uint8_t brake_pct, int16_t steering_ddeg, bool cancel,
                        uint8_t out[SAL_FRAME_LEN])
{
    driver_observe(ecu, now, accel_pct, brake_pct, steering_ddeg, cancel);
    if (cancel && stopping(ecu)) {
        ecu->mrm_status = SAL_MRM_CANCELLED;
        ecu->cancel_report_until = now + SAL_CANCEL_REPORT_MS;
        if (ecu->has_answered) { /* a repeat of the old request must not restart the stop */
            ecu->answered_status = SAL_ACK_REJECTED;
            ecu->answered_reason = SAL_REASON_DRIVER_INPUT;
            ecu->answered_nonce = 0;
        }
        ecu->decel_dms2 = 0;
        ecu->counts[SAL_COUNT_CANCELLED]++;
        return ack(ecu, now, SAL_ACK_IDLE, SAL_REASON_OK, 0, out);
    }
    if (ecu->mrm_status == SAL_MRM_DECELERATING && speed_ckmh <= SAL_STANDSTILL_CKMH) {
        ecu->mrm_status = SAL_MRM_STOPPED;
        return ack(ecu, now, SAL_ACK_ACCEPTED, progress_reason(ecu), ecu->accepted_nonce, out);
    }
    return false;
}

bool sal_ecu_tick(sal_ecu_t *ecu, sal_ms_t now, uint8_t out[SAL_FRAME_LEN])
{
    bool sent = false;
    const bool silent = ecu->has_last_status && now - ecu->last_status > SAL_STATUS_TIMEOUT_MS;
    if (silent && !ecu->dms_lost) {
        /* Flag it and forget the warning: silence is never a reason to brake. */
        ecu->dms_lost = true;
        sequence_reset(ecu);
        ecu->previous_state = -1;
        ecu->has_nonce = false;
        ecu->counts[SAL_COUNT_DMS_LOST]++;
        sent = ack(ecu, now, stopping(ecu) ? SAL_ACK_ACCEPTED : SAL_ACK_IDLE, SAL_REASON_DMS_LOST,
                   stopping(ecu) ? ecu->accepted_nonce : 0, out);
    }
    if (ecu->has_nonce && now > ecu->nonce_expiry) {
        ecu->has_nonce = false;
    }
    if (ecu->mrm_status == SAL_MRM_CANCELLED && now >= ecu->cancel_report_until) {
        ecu->mrm_status = SAL_MRM_NONE;
    }
    if (now >= ecu->next_ack) {
        const sal_ms_t late = now - ecu->next_ack;
        if (stopping(ecu)) {
            sent = seal_ack(ecu, SAL_ACK_ACCEPTED, progress_reason(ecu), ecu->accepted_nonce, out);
        } else if (ecu->has_nonce) {
            sent = seal_ack(ecu, SAL_ACK_NONCE_ISSUED, SAL_REASON_OK, ecu->nonce, out);
        } else if (ecu->mrm_status == SAL_MRM_CANCELLED) {
            sent = seal_ack(ecu, SAL_ACK_IDLE, SAL_REASON_OK, 0, out);
        }
        ecu->next_ack = late < SAL_ACK_PERIOD_MS ? ecu->next_ack + SAL_ACK_PERIOD_MS
                                                 : now + SAL_ACK_PERIOD_MS;
    }
    return sent;
}
