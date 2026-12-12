/* Unit tests of the firmware core that the Python vectors cannot express: the serial framing,
 * comparisons that sit exactly on a time limit, and the board logic (LEDs, the cancel button,
 * who may replace a key) driven through a fake hardware interface. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sal_ecu_app.h"
#include "sal_sensor_app.h"

static int failures, checks;
#define CHECK(cond)                                                                \
    do {                                                                           \
        checks++;                                                                  \
        if (!(cond)) {                                                             \
            failures++;                                                            \
            fprintf(stderr, "%s:%d: CHECK(%s) failed\n", __FILE__, __LINE__, #cond); \
        }                                                                          \
    } while (0)

static const uint8_t KEY[16] = {0x2b, 0x7e, 0x15, 0x16, 0x28, 0xae, 0xd2, 0xa6,
                                0xab, 0xf7, 0x15, 0x88, 0x09, 0xcf, 0x4f, 0x3c};

/* --- serial framing ----------------------------------------------------------------------- */

static void test_link(void)
{
    static sal_link_rx_t rx;
    uint8_t packet[SAL_LINK_MAX_PACKET + 1], wire[SAL_LINK_MAX_WIRE];
    srand(7);
    for (size_t len = 1; len <= SAL_LINK_MAX_PACKET; len++) {
        for (int kind = 0; kind < 4; kind++) { /* random, all zero, no zero, sparse zeros */
            for (size_t i = 0; i < len; i++) {
                const int value = kind == 1 ? 0 : (kind == 2 ? 1 + rand() % 255 : rand() % 3);
                packet[i] = (uint8_t)value;
            }
            const size_t n = sal_link_encode(packet, len, wire);
            size_t got = 0;
            CHECK(n >= len + 5 && n <= SAL_LINK_MAX_WIRE && wire[0] == 0 && wire[n - 1] == 0);
            for (size_t i = 1; i + 1 < n; i++) {
                CHECK(wire[i] != 0 && sal_link_feed(&rx, wire[i]) == 0);
            }
            got = sal_link_feed(&rx, 0);
            CHECK(got == len && memcmp(rx.buf, packet, len) == 0);
        }
    }
    CHECK(sal_link_encode(packet, 0, wire) == 0);
    CHECK(sal_link_encode(packet, SAL_LINK_MAX_PACKET + 1, wire) == 0);

    /* Boot text, a packet with one byte lost, an endless run, a flipped bit: each is dropped
     * and the next whole packet still arrives. */
    const uint8_t good[3] = {SAL_MSG_HELLO, 0x00, 0x7F};
    const size_t n = sal_link_encode(good, sizeof good, wire);
    const uint32_t dropped = rx.dropped;
    const char *boot = "ets Jun  8 2016 00:22:57\r\nrst:0x1 (POWERON_RESET)\r\n";
    size_t got = 0;
    for (const char *c = boot; *c; c++) {
        CHECK(sal_link_feed(&rx, (uint8_t)*c) == 0);
    }
    for (size_t i = 0; i < n; i++) {
        got = sal_link_feed(&rx, wire[i]);
    }
    /* The packet's leading zero ended the boot text, so the packet itself arrives whole. */
    CHECK(got == sizeof good && rx.dropped == dropped + 1);
    for (size_t i = 0; i < n; i++) {
        if (i != 2) {
            got = sal_link_feed(&rx, wire[i]);
        }
    }
    CHECK(got == 0);
    for (int i = 0; i < 1000; i++) {
        CHECK(sal_link_feed(&rx, 0x55) == 0);
    }
    for (size_t i = 0; i < n; i++) {
        got = sal_link_feed(&rx, i == 4 ? (uint8_t)(wire[i] ^ 0x10) : wire[i]); /* a data byte */
    }
    CHECK(got == 0);
    for (size_t i = 0; i < n; i++) {
        got = sal_link_feed(&rx, wire[i]);
    }
    CHECK(got == sizeof good && memcmp(rx.buf, good, sizeof good) == 0);
}

/* --- a DMS written in C, to drive the ECU ------------------------------------------------- */

typedef struct {
    sal_aes128_t aes;
    sal_cmac_t mac;
    sal_sender_t status_tx, request_tx;
    sal_receiver_t ack_rx;
} dms_t;

static uint32_t fixed_nonce = 0x01020304;
static uint32_t test_random(void *ctx)
{
    (void)ctx;
    return fixed_nonce;
}

static void dms_init(dms_t *dms, uint16_t trip)
{
    memset(dms, 0, sizeof *dms);
    sal_aes128_set_key(&dms->aes, KEY);
    sal_cmac_init(&dms->mac, sal_aes128_encrypt, &dms->aes);
    dms->status_tx = (sal_sender_t){SAL_ID_DMS_STATUS, trip, 0};
    dms->request_tx = (sal_sender_t){SAL_ID_MRM_REQUEST, trip, 0};
    dms->ack_rx.can_id = SAL_ID_MRM_ACK;
}

static void dms_status(dms_t *dms, uint8_t state, uint8_t frame[SAL_FRAME_LEN])
{
    const uint8_t payload[SAL_PAYLOAD_LEN] = {state, 0, 0, 0, 0, 0, 0};
    sal_seal(&dms->mac, &dms->status_tx, payload, frame);
}

static void dms_request(dms_t *dms, uint32_t nonce, uint8_t decel, uint8_t frame[SAL_FRAME_LEN])
{
    const uint32_t permit = sal_permit(&dms->mac, nonce, 1, decel, 1);
    const uint8_t payload[SAL_PAYLOAD_LEN] = {1, decel, 1, (uint8_t)(permit >> 24),
                                              (uint8_t)(permit >> 16), (uint8_t)(permit >> 8),
                                              (uint8_t)permit};
    sal_seal(&dms->mac, &dms->request_tx, payload, frame);
}

/* Hold a DMS state for `ms`, a status every 100 ms and a tick every 10 ms. */
static void hold(sal_ecu_t *ecu, dms_t *dms, sal_ms_t *now, uint8_t state, int ms)
{
    uint8_t frame[SAL_FRAME_LEN], out[SAL_FRAME_LEN];
    for (int t = 0; t < ms; t += 10) {
        if (t % 100 == 0) {
            dms_status(dms, state, frame);
            sal_ecu_on_frame(ecu, *now, SAL_ID_DMS_STATUS, frame, sizeof frame, out);
        }
        *now += 10;
        sal_ecu_tick(ecu, *now, out);
    }
}

static uint8_t answer_reason(dms_t *dms, const uint8_t *frame)
{
    uint8_t payload[SAL_PAYLOAD_LEN] = {0xFF, 0xFF};
    CHECK(sal_open(&dms->mac, &dms->ack_rx, frame, SAL_FRAME_LEN, payload, NULL) == SAL_OPEN_OK);
    return payload[1];
}

/* Python compares floats; these pin the limits down in whole milliseconds. */
static void test_ecu_limits(void)
{
    static sal_ecu_t ecu;
    dms_t dms;
    uint8_t frame[SAL_FRAME_LEN], out[SAL_FRAME_LEN];
    for (int extra = 0; extra <= 1; extra++) { /* heartbeat gap: 300 ms is fine, 301 is lost */
        sal_ms_t now = 5000;
        dms_init(&dms, 1);
        sal_ecu_init(&ecu, &dms.mac, 1, test_random, NULL);
        dms_status(&dms, SAL_STATE_MONITORING, frame);
        sal_ecu_on_frame(&ecu, now, SAL_ID_DMS_STATUS, frame, sizeof frame, out);
        sal_ecu_tick(&ecu, now + SAL_STATUS_TIMEOUT_MS + extra, out);
        CHECK(ecu.dms_lost == (extra == 1));
        CHECK(!sal_ecu_stop_active(&ecu)); /* silence never brakes */
    }
    for (int extra = 0; extra <= 1; extra++) { /* nonce: valid at 4000 ms, expired at 4001 */
        sal_ms_t now = 5000;
        dms_init(&dms, 1);
        sal_ecu_init(&ecu, &dms.mac, 1, test_random, NULL);
        hold(&ecu, &dms, &now, SAL_STATE_MONITORING, 300);
        hold(&ecu, &dms, &now, SAL_STATE_ALERT, 1500);
        const sal_ms_t issued = now;
        hold(&ecu, &dms, &now, SAL_STATE_VERIFICATION, 3900);
        dms_status(&dms, SAL_STATE_VERIFICATION, frame);
        sal_ecu_on_frame(&ecu, now, SAL_ID_DMS_STATUS, frame, sizeof frame, out);
        dms_request(&dms, fixed_nonce, 25, frame);
        CHECK(sal_ecu_on_frame(&ecu, issued + SAL_NONCE_LIFETIME_MS + extra, SAL_ID_MRM_REQUEST,
                               frame, sizeof frame, out));
        CHECK(answer_reason(&dms, out) == (extra ? SAL_REASON_NONCE_EXPIRED : SAL_REASON_OK));
        CHECK(sal_ecu_stop_active(&ecu) == (extra == 0));
        CHECK(sal_ecu_decel_dms2(&ecu) == (extra ? 0 : 25));
    }
    for (int extra = 0; extra <= 1; extra++) { /* a brake press counts for 1000 ms, not 1001 */
        sal_ms_t now = 5000;
        dms_init(&dms, 1);
        sal_ecu_init(&ecu, &dms.mac, 1, test_random, NULL);
        hold(&ecu, &dms, &now, SAL_STATE_MONITORING, 300);
        hold(&ecu, &dms, &now, SAL_STATE_ALERT, 1500);
        hold(&ecu, &dms, &now, SAL_STATE_VERIFICATION, 2500);
        sal_ecu_on_vehicle(&ecu, now, 7200, 13, SAL_BRAKE_INPUT_PCT, 0, false, out);
        dms_request(&dms, fixed_nonce, 25, frame);
        CHECK(sal_ecu_on_frame(&ecu, now + SAL_DRIVER_WINDOW_MS + extra, SAL_ID_MRM_REQUEST,
                               frame, sizeof frame, out));
        CHECK(answer_reason(&dms, out) == (extra ? SAL_REASON_OK : SAL_REASON_DRIVER_INPUT));
    }
    /* Fed faster than it can remember, the driver history forgets the oldest, without harm. */
    sal_ms_t now = 5000;
    sal_ecu_init(&ecu, &dms.mac, 1, test_random, NULL);
    for (int i = 0; i < 3 * SAL_DRIVER_HISTORY; i++) {
        sal_ecu_on_vehicle(&ecu, now + i, 7200, 13, 0, 0, false, out);
    }
    CHECK(ecu.history_n <= SAL_DRIVER_HISTORY && !ecu.has_last_input);
}

/* --- the ECU board through a fake hardware interface -------------------------------------- */

static struct {
    sal_ms_t now;
    sal_aes128_t aes;
    bool break_aes, cancel, boot, led_status, led_brake, nv_fail;
    uint8_t nv[SAL_ECU_NV_LEN];
    size_t nv_len;
    sal_link_rx_t rx;
    uint8_t info[SAL_INFO_LEN], state[4], ack[SAL_FRAME_LEN];
    int infos, states, acks;
} board;

static int64_t hal_now(void *ctx) { (void)ctx; return board.now; }
static void hal_write(void *ctx, const uint8_t *data, size_t len)
{
    (void)ctx;
    for (size_t i = 0; i < len; i++) {
        const size_t n = sal_link_feed(&board.rx, data[i]);
        if (n == 1 + SAL_INFO_LEN && board.rx.buf[0] == SAL_MSG_INFO) {
            memcpy(board.info, board.rx.buf + 1, SAL_INFO_LEN);
            board.infos++;
        } else if (n == 5 && board.rx.buf[0] == SAL_MSG_STATE) {
            memcpy(board.state, board.rx.buf + 1, 4);
            board.states++;
        } else if (n == 3 + SAL_FRAME_LEN && board.rx.buf[0] == SAL_MSG_CAN_OUT) {
            CHECK(board.rx.buf[1] == 0x00 && board.rx.buf[2] == 0xF1); /* only ever 0x0F1 */
            memcpy(board.ack, board.rx.buf + 3, SAL_FRAME_LEN);
            board.acks++;
        }
    }
}
static bool hal_nv_load(void *ctx, uint8_t *record, size_t len)
{
    (void)ctx;
    if (board.nv_len != len) {
        return false;
    }
    memcpy(record, board.nv, len);
    return true;
}
static bool hal_nv_store(void *ctx, const uint8_t *record, size_t len)
{
    (void)ctx;
    if (board.nv_fail || len > sizeof board.nv) {
        return false;
    }
    memcpy(board.nv, record, len);
    board.nv_len = len;
    return true;
}
static void hal_set_key(void *ctx, const uint8_t key[16]) { (void)ctx; sal_aes128_set_key(&board.aes, key); }
static void hal_encrypt(void *ctx, const uint8_t in[16], uint8_t out[16])
{
    (void)ctx;
    sal_aes128_encrypt(&board.aes, in, out);
    out[5] ^= (uint8_t)board.break_aes;
}
static bool hal_cancel(void *ctx) { (void)ctx; return board.cancel; }
static bool hal_boot(void *ctx) { (void)ctx; return board.boot; }
static void hal_leds(void *ctx, bool status, bool brake)
{
    (void)ctx;
    board.led_status = status;
    board.led_brake = brake;
}
static const sal_ecu_hal_t HAL = {NULL, hal_now, test_random, hal_write, hal_nv_load,
                                  hal_nv_store, hal_set_key, hal_encrypt, hal_cancel, hal_boot,
                                  hal_leds};

static void to_board(sal_ecu_app_t *app, uint8_t type, const uint8_t *body, size_t len)
{
    uint8_t packet[SAL_LINK_MAX_PACKET], wire[SAL_LINK_MAX_WIRE];
    packet[0] = type;
    if (len > 0) {
        memcpy(packet + 1, body, len);
    }
    sal_ecu_app_rx(app, wire, sal_link_encode(packet, len + 1, wire));
}

static void run_board(sal_ecu_app_t *app, int ms)
{
    for (int i = 0; i < ms; i++) {
        board.now++;
        sal_ecu_app_poll(app);
    }
}

/* Statuses through the serial link for `ms`, as the laptop bridge forwards them. */
static void board_hold(sal_ecu_app_t *app, dms_t *dms, uint8_t state, int ms)
{
    uint8_t body[2 + SAL_FRAME_LEN] = {0x01, 0xA0};
    for (int t = 0; t < ms; t += 100) {
        dms_status(dms, state, body + 2);
        to_board(app, SAL_MSG_CAN_IN, body, sizeof body);
        run_board(app, 100);
    }
}

static void test_ecu_board(void)
{
    static sal_ecu_app_t app;
    dms_t dms;
    const uint8_t start_1[6] = {0, 1, 0, 0, 0, 0}, start_2[6] = {0, 2, 0, 0, 0, 0};
    const uint8_t start_3[6] = {0, 3, 0, 0, 0, 0}, start_9[6] = {0, 9, 0, 0, 0, 0};
    uint8_t other_key[16], kcv[SAL_KCV_LEN], body[2 + SAL_FRAME_LEN] = {0x00, 0xF0};
    memset(&board, 0, sizeof board);
    board.now = 100000;

    board.break_aes = true; /* an AES that gives wrong answers: the board refuses to run */
    sal_ecu_app_init(&app, &HAL);
    to_board(&app, SAL_MSG_PROVISION, KEY, 16);
    CHECK(board.info[12] == SAL_FAULT_SELF_TEST && board.info[13] == SAL_REFUSED_FAULT);
    CHECK(board.nv_len == 0);
    board.break_aes = false;

    sal_ecu_app_init(&app, &HAL); /* a new board: no key, will not start */
    CHECK(board.info[0] == SAL_PROTO_VERSION && board.info[1] == SAL_BOARD_ECU);
    CHECK(board.info[2] == 0 && board.info[12] == SAL_FAULT_NONE);
    to_board(&app, SAL_MSG_START, start_1, sizeof start_1);
    CHECK(board.info[13] == SAL_REFUSED_NO_KEY && !app.running);
    to_board(&app, SAL_MSG_PROVISION, KEY, 15);
    CHECK(board.info[13] == SAL_REFUSED_BAD_LENGTH && !app.provisioned);
    to_board(&app, SAL_MSG_PROVISION, KEY, 16);
    CHECK(board.info[2] == SAL_INFO_PROVISIONED && board.info[13] == SAL_REFUSED_NONE);
    memcpy(kcv, board.info + 3, SAL_KCV_LEN);

    memset(other_key, 0x42, sizeof other_key); /* a second key needs a hand on BOOT */
    to_board(&app, SAL_MSG_PROVISION, other_key, 16);
    CHECK(board.info[13] == SAL_REFUSED_HOLD_BOOT && memcmp(board.info + 3, kcv, 3) == 0);
    board.boot = true;
    to_board(&app, SAL_MSG_PROVISION, other_key, 16);
    CHECK(board.info[13] == SAL_REFUSED_NONE && memcmp(board.info + 3, kcv, 3) != 0);
    to_board(&app, SAL_MSG_PROVISION, KEY, 16);
    board.boot = false;
    CHECK(memcmp(board.info + 3, kcv, 3) == 0);

    run_board(&app, 1); /* waiting for the laptop: the status LED blinks, the brake LED is off */
    CHECK(!board.led_brake && board.states == 0);
    to_board(&app, SAL_MSG_START, start_1, 5);
    CHECK(board.info[13] == SAL_REFUSED_BAD_LENGTH);
    to_board(&app, SAL_MSG_START, start_1, sizeof start_1);
    CHECK(board.info[2] == (SAL_INFO_PROVISIONED | SAL_INFO_RUNNING) && board.info[7] == 1);
    to_board(&app, SAL_MSG_START, start_1, sizeof start_1);
    CHECK(board.info[13] == SAL_REFUSED_OLD_TRIP && app.running && board.info[7] == 1);
    to_board(&app, SAL_MSG_START, start_2, sizeof start_2); /* the laptop side restarted */
    CHECK(board.info[13] == SAL_REFUSED_NONE && app.running && board.info[7] == 2);

    sal_ecu_app_init(&app, &HAL); /* power cycle: the key and the trip survive; trip 2 is used up */
    CHECK(board.info[2] == SAL_INFO_PROVISIONED && board.info[7] == 2);
    to_board(&app, SAL_MSG_START, start_2, sizeof start_2);
    CHECK(board.info[13] == SAL_REFUSED_OLD_TRIP && !app.running);
    board.boot = true; /* the same key again keeps the trips; another key starts them afresh */
    to_board(&app, SAL_MSG_PROVISION, KEY, 16);
    CHECK(board.info[13] == SAL_REFUSED_NONE && board.info[7] == 2);
    to_board(&app, SAL_MSG_PROVISION, other_key, 16);
    CHECK(board.info[13] == SAL_REFUSED_NONE && board.info[7] == 0);
    to_board(&app, SAL_MSG_PROVISION, KEY, 16);
    board.boot = false;
    to_board(&app, SAL_MSG_START, start_2, sizeof start_2);
    CHECK(app.running && board.info[7] == 2);

    run_board(&app, 50); /* no DMS yet: status LED on, state reported, nothing braked */
    CHECK(board.led_status && !board.led_brake && board.states >= 2);
    CHECK((board.state[0] & (SAL_STATE_STOP_ACTIVE | SAL_STATE_DMS_SEEN)) == 0);
    dms_init(&dms, 3);
    board_hold(&app, &dms, SAL_STATE_MONITORING, 500);
    CHECK(!board.led_status && (board.state[0] & SAL_STATE_DMS_SEEN));
    CHECK(board.info[9] == 3); /* the DMS trip was written to flash and reported */
    run_board(&app, 190); /* the last heartbeat was 100 ms before the hold ended */
    CHECK(!board.led_status); /* 290 ms of silence: fine */
    run_board(&app, 20);
    CHECK(board.led_status && (board.state[0] & SAL_STATE_DMS_LOST)); /* 310 ms: lost */
    CHECK(!board.led_brake && !(board.state[0] & SAL_STATE_STOP_ACTIVE));

    board_hold(&app, &dms, SAL_STATE_MONITORING, 300); /* a full, honest stop */
    board_hold(&app, &dms, SAL_STATE_ALERT, 1500);
    board_hold(&app, &dms, SAL_STATE_VERIFICATION, 2500);
    dms_request(&dms, fixed_nonce, 25, body + 2);
    to_board(&app, SAL_MSG_CAN_IN, body, sizeof body - 1); /* one byte short: refused */
    run_board(&app, 5);
    CHECK(!(board.state[0] & SAL_STATE_STOP_ACTIVE) && app.ecu.counts[SAL_REASON_BAD_TAG] == 1);
    to_board(&app, SAL_MSG_CAN_IN, body, 1); /* not even a CAN ID: ignored */
    CHECK(app.ecu.counts[SAL_REASON_BAD_TAG] == 1);
    to_board(&app, SAL_MSG_CAN_IN, body, sizeof body);
    run_board(&app, 5);
    CHECK((board.state[0] & SAL_STATE_STOP_ACTIVE) && board.state[1] == 25 && board.led_brake);
    CHECK(board.state[2] == SAL_MRM_DECELERATING && board.acks > 0);
    to_board(&app, SAL_MSG_START, start_3, sizeof start_3); /* no restart out of a stop */
    run_board(&app, 5);
    CHECK(board.info[13] == SAL_REFUSED_RUNNING && board.info[7] == 2);
    CHECK((board.state[0] & SAL_STATE_STOP_ACTIVE) && board.led_brake);

    board.cancel = true; /* contact bounce is not a press; 10 ms held is */
    run_board(&app, 5);
    board.cancel = false;
    run_board(&app, 40);
    CHECK((board.state[0] & SAL_STATE_STOP_ACTIVE) && !(board.state[0] & SAL_STATE_CANCEL));
    board.cancel = true;
    run_board(&app, 25);
    CHECK(!(board.state[0] & SAL_STATE_STOP_ACTIVE) && (board.state[0] & SAL_STATE_CANCEL));
    CHECK(board.state[2] == SAL_MRM_CANCELLED && !board.led_brake);
    board.cancel = false;

    const uint8_t pedals[6] = {0x1C, 0x20, 0, 0, 101, 0}; /* 101 %: not a pedal position */
    to_board(&app, SAL_MSG_VEHICLE, pedals, sizeof pedals);
    CHECK(!app.have_vehicle);
    srand(11); /* line noise never crashes the board or starts a stop */
    for (int i = 0; i < 200000; i++) {
        const uint8_t byte = (uint8_t)(rand() % 7 == 0 ? 0 : rand());
        sal_ecu_app_rx(&app, &byte, 1);
    }
    run_board(&app, 2100);
    CHECK(!(board.state[0] & SAL_STATE_STOP_ACTIVE) && !board.led_brake);

    app.ecu.distrusted = true; /* nor out of the lock-out: that takes the reset button */
    to_board(&app, SAL_MSG_START, start_3, sizeof start_3);
    CHECK(board.info[13] == SAL_REFUSED_RUNNING && app.ecu.distrusted);
    app.ecu.distrusted = false;
    to_board(&app, SAL_MSG_START, start_9, sizeof start_9);
    CHECK(board.info[13] == SAL_REFUSED_NONE && board.info[7] == 9);
}

int main(void)
{
    test_link();
    test_ecu_limits();
    test_ecu_board();
    printf("core: %d checks, %d failed\n", checks, failures);
    return failures == 0 ? 0 : 1;
}
