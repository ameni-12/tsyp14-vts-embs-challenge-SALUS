#include "sal_ecu_app.h"

#include <string.h>

#define NV_VERSION 1
#define VEHICLE_PERIOD_MS 10
#define STATE_PERIOD_MS 20
#define COUNTS_PERIOD_MS 1000
#define CANCEL_PRESS_MS 10   /* held this long before it counts: rejects contact bounce */
#define CANCEL_RELEASE_MS 30

static const uint8_t RFC4493_KEY[16] = {0x2b, 0x7e, 0x15, 0x16, 0x28, 0xae, 0xd2, 0xa6,
                                        0xab, 0xf7, 0x15, 0x88, 0x09, 0xcf, 0x4f, 0x3c};

static void put16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}

static uint16_t get16(const uint8_t *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8) | p[1]);
}

static void send(sal_ecu_app_t *app, uint8_t type, const uint8_t *body, size_t len)
{
    uint8_t packet[SAL_LINK_MAX_PACKET];
    uint8_t wire[SAL_LINK_MAX_WIRE];
    packet[0] = type;
    memcpy(packet + 1, body, len);
    const size_t n = sal_link_encode(packet, len + 1, wire);
    if (n > 0) {
        app->hal.serial_write(app->hal.ctx, wire, n);
    }
}

static void send_info(sal_ecu_app_t *app)
{
    uint8_t body[SAL_INFO_LEN] = {SAL_PROTO_VERSION, SAL_BOARD_ECU};
    body[2] = (uint8_t)((app->provisioned ? SAL_INFO_PROVISIONED : 0) |
                        (app->running ? SAL_INFO_RUNNING : 0) |
                        (app->hal.boot_pressed(app->hal.ctx) ? SAL_INFO_BOOT_HELD : 0));
    memcpy(body + 3, app->kcv, SAL_KCV_LEN);
    put16(body + 6, app->ack_trip);
    put16(body + 8, app->status_trip);
    put16(body + 10, app->request_trip);
    body[12] = app->fault;
    body[13] = app->refused;
    send(app, SAL_MSG_INFO, body, sizeof body);
}

/* --- the record kept in flash: key and the trips that keep old recordings stale ----------- */

static bool store(sal_ecu_app_t *app, const uint8_t *key)
{
    uint8_t record[SAL_ECU_NV_LEN] = {NV_VERSION, 1};
    memcpy(record + 2, key, 16);
    put16(record + 18, app->ack_trip);
    put16(record + 20, app->status_trip);
    put16(record + 22, app->request_trip);
    put16(record + 24, sal_crc16(record, 24));
    const bool ok = app->hal.nv_store(app->hal.ctx, record, sizeof record);
    sal_wipe(record, sizeof record);
    if (!ok) {
        app->fault = SAL_FAULT_STORAGE;
    }
    return ok;
}

/* Trips change rarely (once per DMS start), so the key is read back rather than kept in RAM
 * a second time. */
static bool store_trips(sal_ecu_app_t *app)
{
    uint8_t record[SAL_ECU_NV_LEN];
    bool ok = app->hal.nv_load(app->hal.ctx, record, sizeof record);
    ok = ok && store(app, record + 2);
    sal_wipe(record, sizeof record);
    return ok;
}

static void use_key(sal_ecu_app_t *app, const uint8_t *key)
{
    static const uint8_t label[] = SAL_KCV_LABEL;
    uint8_t full[SAL_BLOCK];
    app->hal.aes_set_key(app->hal.ctx, key);
    sal_cmac_init(&app->mac, app->hal.aes_encrypt, app->hal.ctx);
    sal_cmac(&app->mac, label, sizeof label - 1, full);
    memcpy(app->kcv, full, SAL_KCV_LEN);
    app->provisioned = true;
}

void sal_ecu_app_init(sal_ecu_app_t *app, const sal_ecu_hal_t *hal)
{
    uint8_t record[SAL_ECU_NV_LEN];
    memset(app, 0, sizeof *app);
    app->hal = *hal;
    /* Refuse to run on an AES that does not give the published answers. */
    hal->aes_set_key(hal->ctx, RFC4493_KEY);
    sal_cmac_init(&app->mac, hal->aes_encrypt, hal->ctx);
    if (!sal_cmac_self_test(&app->mac)) {
        app->fault = SAL_FAULT_SELF_TEST;
    } else if (hal->nv_load(hal->ctx, record, sizeof record) && record[0] == NV_VERSION &&
               record[1] == 1 && get16(record + 24) == sal_crc16(record, 24)) {
        app->ack_trip = get16(record + 18);
        app->status_trip = get16(record + 20);
        app->request_trip = get16(record + 22);
        use_key(app, record + 2);
    }
    sal_wipe(record, sizeof record);
    send_info(app);
}

/* --- commands from the laptop ------------------------------------------------------------- */

static void provision(sal_ecu_app_t *app, const uint8_t *body, size_t len)
{
    if (app->fault == SAL_FAULT_SELF_TEST) {
        app->refused = SAL_REFUSED_FAULT;
    } else if (len != 16) {
        app->refused = SAL_REFUSED_BAD_LENGTH;
    } else if (app->provisioned && !app->hal.boot_pressed(app->hal.ctx)) {
        app->refused = SAL_REFUSED_HOLD_BOOT; /* replacing a key needs a hand on the board */
    } else {
        uint8_t record[SAL_ECU_NV_LEN];
        const bool same_key = app->provisioned &&
                              app->hal.nv_load(app->hal.ctx, record, sizeof record) &&
                              sal_equal(record + 2, body, 16);
        sal_wipe(record, sizeof record);
        app->running = false;
        if (!same_key) { /* frames under the old key no longer verify: trips start afresh */
            app->ack_trip = app->status_trip = app->request_trip = 0;
        }
        app->fault = SAL_FAULT_NONE;
        if (store(app, body)) {
            use_key(app, body);
        } else {
            app->provisioned = false;
        }
    }
}

static void start(sal_ecu_app_t *app, const uint8_t *body, size_t len)
{
    if (len != 6) {
        app->refused = SAL_REFUSED_BAD_LENGTH;
    } else if (app->fault != SAL_FAULT_NONE) {
        app->refused = SAL_REFUSED_FAULT;
    } else if (!app->provisioned) {
        app->refused = SAL_REFUSED_NO_KEY;
    } else if (app->running && (sal_ecu_stop_active(&app->ecu) || app->ecu.distrusted)) {
        /* The laptop may restart an idle ECU (its own process restarted). It may not restart
         * one out of a stop or out of the lock-out: that takes the board's reset button. */
        app->refused = SAL_REFUSED_RUNNING;
    } else if (get16(body) <= app->ack_trip) {
        app->refused = SAL_REFUSED_OLD_TRIP; /* answers sealed on a used trip would be replays */
    } else {
        const uint16_t status_floor = get16(body + 2), request_floor = get16(body + 4);
        app->ack_trip = get16(body);
        app->status_trip = status_floor > app->status_trip ? status_floor : app->status_trip;
        app->request_trip = request_floor > app->request_trip ? request_floor : app->request_trip;
        if (store_trips(app)) { /* written before the first answer is sealed */
            sal_ecu_init(&app->ecu, &app->mac, app->ack_trip, app->hal.random32, app->hal.ctx);
            sal_receiver_resume(&app->ecu.status_rx, SAL_ID_DMS_STATUS, app->status_trip);
            sal_receiver_resume(&app->ecu.request_rx, SAL_ID_MRM_REQUEST, app->request_trip);
            app->have_vehicle = false;
            app->running = true;
        }
    }
}

static void on_packet(sal_ecu_app_t *app, const uint8_t *packet, size_t len)
{
    const uint8_t *body = packet + 1;
    const size_t body_len = len - 1;
    uint8_t out[2 + SAL_FRAME_LEN];
    const sal_ms_t now = app->hal.now_ms(app->hal.ctx);
    app->refused = SAL_REFUSED_NONE;
    switch (packet[0]) {
    case SAL_MSG_HELLO:
        send_info(app);
        break;
    case SAL_MSG_PROVISION:
        provision(app, body, body_len);
        send_info(app);
        break;
    case SAL_MSG_START:
        start(app, body, body_len);
        send_info(app);
        break;
    case SAL_MSG_CAN_IN:
        /* The frame as it was on the bus, whatever its length: the ECU refuses odd ones. */
        if (app->running && body_len >= 2 && body_len <= 2 + SAL_CAN_MAX_DATA &&
            sal_ecu_on_frame(&app->ecu, now, get16(body), body + 2, body_len - 2, out + 2)) {
            put16(out, SAL_ID_MRM_ACK);
            send(app, SAL_MSG_CAN_OUT, out, sizeof out);
        }
        break;
    case SAL_MSG_VEHICLE:
        if (body_len == 6 && body[4] <= 100 && body[5] <= 100) {
            app->speed_ckmh = get16(body);
            app->steering_ddeg = (int16_t)get16(body + 2);
            app->accel_pct = body[4];
            app->brake_pct = body[5];
            app->have_vehicle = true;
        }
        break;
    default:
        break; /* unknown type: ignored */
    }
}

void sal_ecu_app_rx(sal_ecu_app_t *app, const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        const size_t packet_len = sal_link_feed(&app->rx, data[i]);
        if (packet_len > 0) {
            on_packet(app, app->rx.buf, packet_len);
            sal_wipe(app->rx.buf, sizeof app->rx.buf); /* it may have carried a key */
        }
    }
}

/* --- the loop ----------------------------------------------------------------------------- */

static void read_cancel(sal_ecu_app_t *app, sal_ms_t now)
{
    const bool raw = app->hal.cancel_pressed(app->hal.ctx);
    if (raw != app->cancel_raw) {
        app->cancel_raw = raw;
        app->cancel_since = now;
    }
    if (raw != app->cancel &&
        now - app->cancel_since >= (raw ? CANCEL_PRESS_MS : CANCEL_RELEASE_MS)) {
        app->cancel = raw;
    }
}

static void set_leds(sal_ecu_app_t *app, sal_ms_t now)
{
    bool status;
    if (app->fault != SAL_FAULT_NONE) {
        status = (now / 50) % 2 == 0; /* 10 Hz: the board will not run */
    } else if (!app->running) {
        status = (now / 500) % 2 == 0; /* 1 Hz: waiting for a key or for the laptop */
    } else if (app->ecu.distrusted) {
        status = (now / 100) % 2 == 0; /* 5 Hz: the DMS is locked out */
    } else {
        status = !app->ecu.has_last_status || app->ecu.dms_lost; /* on: no DMS heartbeat */
    }
    app->hal.set_leds(app->hal.ctx, status, app->running && sal_ecu_stop_active(&app->ecu));
}

static void send_state(sal_ecu_app_t *app, sal_ms_t now)
{
    uint8_t body[4];
    body[0] = (uint8_t)((sal_ecu_stop_active(&app->ecu) ? SAL_STATE_STOP_ACTIVE : 0) |
                        (app->cancel ? SAL_STATE_CANCEL : 0) |
                        (app->ecu.dms_lost ? SAL_STATE_DMS_LOST : 0) |
                        (app->ecu.distrusted ? SAL_STATE_DISTRUSTED : 0) |
                        (app->ecu.has_last_status ? SAL_STATE_DMS_SEEN : 0));
    body[1] = sal_ecu_decel_dms2(&app->ecu);
    body[2] = app->ecu.mrm_status;
    body[3] = sal_ecu_failure_count(&app->ecu, now);
    if (now >= app->next_state || memcmp(body, app->last_state, sizeof body) != 0) {
        memcpy(app->last_state, body, sizeof body);
        app->next_state = now + STATE_PERIOD_MS;
        send(app, SAL_MSG_STATE, body, sizeof body);
    }
}

static void send_counts(sal_ecu_app_t *app)
{
    uint8_t body[2 * SAL_COUNT_N];
    for (size_t i = 0; i < SAL_COUNT_N; i++) {
        const uint32_t count = app->ecu.counts[i];
        put16(body + 2 * i, count > 0xFFFF ? 0xFFFF : (uint16_t)count);
    }
    send(app, SAL_MSG_COUNTS, body, sizeof body);
}

void sal_ecu_app_poll(sal_ecu_app_t *app)
{
    const sal_ms_t now = app->hal.now_ms(app->hal.ctx);
    uint8_t out[2 + SAL_FRAME_LEN];
    read_cancel(app, now);
    if (app->running) {
        bool sent = false;
        if (now >= app->next_vehicle) {
            app->next_vehicle = now + VEHICLE_PERIOD_MS;
            /* Until the simulated car reports, assume it is moving and the driver is idle. */
            sent = sal_ecu_on_vehicle(&app->ecu, now, app->have_vehicle ? app->speed_ckmh : 0xFFFF,
                                      app->accel_pct, app->brake_pct, app->steering_ddeg,
                                      app->cancel, out + 2);
        }
        if (!sent) {
            sent = sal_ecu_tick(&app->ecu, now, out + 2);
        }
        if (sent) {
            put16(out, SAL_ID_MRM_ACK);
            send(app, SAL_MSG_CAN_OUT, out, sizeof out);
        }
        if (app->ecu.rx_trip_changed) {
            app->ecu.rx_trip_changed = false;
            app->status_trip = app->ecu.status_rx.last_trip;
            app->request_trip = app->ecu.request_rx.last_trip;
            (void)store_trips(app);
            send_info(app);
        }
        if (app->ecu.ack_exhausted) {
            app->running = false; /* 16 million answers on one trip: needs a restart */
            send_info(app);
        } else {
            send_state(app, now);
            if (now >= app->next_counts) {
                app->next_counts = now + COUNTS_PERIOD_MS;
                send_counts(app);
            }
        }
    }
    set_leds(app, now);
}
