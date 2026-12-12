#include "sal_sensor_app.h"

#include <string.h>

#include "sal_proto.h"

#define NV_VERSION 1
#define POLL_PERIOD_MS 20
#define INIT_RETRY_MS 1000
#define MAX_SAMPLES_PER_POLL 8

/* MAX30102 registers (datasheet, register map). */
enum {
    REG_FIFO_WR_PTR = 0x04,
    REG_OVF_COUNTER = 0x05,
    REG_FIFO_RD_PTR = 0x06,
    REG_FIFO_DATA = 0x07,
    REG_FIFO_CONFIG = 0x08,
    REG_MODE_CONFIG = 0x09,
    REG_SPO2_CONFIG = 0x0A,
    REG_LED1_PA = 0x0C, /* red */
    REG_LED2_PA = 0x0D, /* infrared */
    REG_PART_ID = 0xFF,
};
#define PART_ID_MAX30102 0x15
#define MODE_RESET 0x40
#define MODE_SPO2 0x03        /* red and infrared */
#define FIFO_AVG4_ROLLOVER 0x50 /* average 4 samples, overwrite when full */
#define SPO2_4096NA_100HZ_18BIT 0x27
#ifndef SAL_SENSOR_LED_CURRENT
#define SAL_SENSOR_LED_CURRENT 0x24 /* 7.2 mA in steps of 0.2 mA; tune on the real module */
#endif

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static void send(sal_sensor_app_t *app, const uint8_t *packet, size_t len)
{
    uint8_t wire[SAL_LINK_MAX_WIRE];
    const size_t n = sal_link_encode(packet, len, wire);
    if (n > 0) {
        app->hal.serial_write(app->hal.ctx, wire, n);
    }
}

static void send_info(sal_sensor_app_t *app)
{
    uint8_t packet[1 + SAL_INFO_LEN] = {SAL_MSG_INFO, SAL_PROTO_VERSION, SAL_BOARD_SENSOR};
    packet[3] = (uint8_t)((app->provisioned ? SAL_INFO_PROVISIONED : 0) |
                          (app->streaming ? SAL_INFO_RUNNING : 0) |
                          (app->hal.boot_pressed(app->hal.ctx) ? SAL_INFO_BOOT_HELD : 0));
    memcpy(packet + 4, app->kcv, SAL_KCV_LEN);
    packet[13] = app->fault;
    packet[14] = app->refused;
    send(app, packet, sizeof packet);
}

static void use_key(sal_sensor_app_t *app, const uint8_t *key)
{
    static const uint8_t label[] = SAL_KCV_LABEL;
    uint8_t digest[SAL_SHA256_LEN];
    memcpy(app->key, key, SAL_SENSOR_KEY_LEN);
    sal_hmac_sha256(app->key, sizeof app->key, label, sizeof label - 1, NULL, 0, NULL, 0, digest);
    memcpy(app->kcv, digest, SAL_KCV_LEN);
    app->provisioned = true;
}

void sal_sensor_app_init(sal_sensor_app_t *app, const sal_sensor_hal_t *hal)
{
    uint8_t record[SAL_SENSOR_NV_LEN];
    memset(app, 0, sizeof *app);
    app->hal = *hal;
    if (hal->nv_load(hal->ctx, record, sizeof record) && record[0] == NV_VERSION &&
        record[1] == 1 &&
        sal_crc16(record, sizeof record - 2) ==
            (uint16_t)(((uint16_t)record[sizeof record - 2] << 8) | record[sizeof record - 1])) {
        use_key(app, record + 2);
    }
    sal_wipe(record, sizeof record);
    send_info(app);
}

/* --- commands from the laptop ------------------------------------------------------------- */

static void provision(sal_sensor_app_t *app, const uint8_t *body, size_t len)
{
    uint8_t record[SAL_SENSOR_NV_LEN] = {NV_VERSION, 1};
    if (len != SAL_SENSOR_KEY_LEN) {
        app->refused = SAL_REFUSED_BAD_LENGTH;
        return;
    }
    if (app->provisioned && !app->hal.boot_pressed(app->hal.ctx)) {
        app->refused = SAL_REFUSED_HOLD_BOOT;
        return;
    }
    memcpy(record + 2, body, SAL_SENSOR_KEY_LEN);
    const uint16_t crc = sal_crc16(record, sizeof record - 2);
    record[sizeof record - 2] = (uint8_t)(crc >> 8);
    record[sizeof record - 1] = (uint8_t)crc;
    app->streaming = false;
    if (app->hal.nv_store(app->hal.ctx, record, sizeof record)) {
        use_key(app, body);
        if (app->fault == SAL_FAULT_STORAGE) {
            app->fault = SAL_FAULT_NONE;
        }
    } else {
        app->fault = SAL_FAULT_STORAGE;
    }
    sal_wipe(record, sizeof record);
}

static void on_packet(sal_sensor_app_t *app, const uint8_t *packet, size_t len)
{
    app->refused = SAL_REFUSED_NONE;
    switch (packet[0]) {
    case SAL_MSG_HELLO:
        break;
    case SAL_MSG_PROVISION:
        provision(app, packet + 1, len - 1);
        break;
    case SAL_MSG_STREAM:
        if (len - 1 != SAL_NONCE_LEN) {
            app->refused = SAL_REFUSED_BAD_LENGTH;
        } else if (!app->provisioned) {
            app->refused = SAL_REFUSED_NO_KEY;
        } else { /* a new session: numbering starts again under the laptop's nonce */
            memcpy(app->nonce, packet + 1, SAL_NONCE_LEN);
            app->seq = 0;
            app->batch_n = 0;
            app->gap = true;
            app->streaming = true;
        }
        break;
    default:
        return; /* unknown type: ignored, not answered */
    }
    send_info(app);
}

void sal_sensor_app_rx(sal_sensor_app_t *app, const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        const size_t packet_len = sal_link_feed(&app->rx, data[i]);
        if (packet_len > 0) {
            on_packet(app, app->rx.buf, packet_len);
            sal_wipe(app->rx.buf, sizeof app->rx.buf); /* it may have carried a key */
        }
    }
}

/* --- the MAX30102 ------------------------------------------------------------------------- */

static bool sensor_init(sal_sensor_app_t *app)
{
    const sal_sensor_hal_t *h = &app->hal;
    uint8_t value = 0;
    if (!h->i2c_read(h->ctx, REG_PART_ID, &value, 1) || value != PART_ID_MAX30102 ||
        !h->i2c_write(h->ctx, REG_MODE_CONFIG, MODE_RESET)) {
        return false;
    }
    for (int tries = 0; tries < 50; tries++) { /* the reset bit clears itself */
        if (!h->i2c_read(h->ctx, REG_MODE_CONFIG, &value, 1)) {
            return false;
        }
        if ((value & MODE_RESET) == 0) {
            break;
        }
    }
    return (value & MODE_RESET) == 0 &&
           h->i2c_write(h->ctx, REG_FIFO_CONFIG, FIFO_AVG4_ROLLOVER) &&
           h->i2c_write(h->ctx, REG_SPO2_CONFIG, SPO2_4096NA_100HZ_18BIT) &&
           h->i2c_write(h->ctx, REG_LED1_PA, SAL_SENSOR_LED_CURRENT) &&
           h->i2c_write(h->ctx, REG_LED2_PA, SAL_SENSOR_LED_CURRENT) &&
           h->i2c_write(h->ctx, REG_FIFO_WR_PTR, 0) && h->i2c_write(h->ctx, REG_OVF_COUNTER, 0) &&
           h->i2c_write(h->ctx, REG_FIFO_RD_PTR, 0) &&
           h->i2c_write(h->ctx, REG_MODE_CONFIG, MODE_SPO2);
}

static void send_batch(sal_sensor_app_t *app, int64_t now)
{
    static const uint8_t label[] = SAL_BATCH_LABEL;
    uint8_t packet[1 + SAL_BATCH_HEADER + sizeof app->samples + SAL_BATCH_MAC];
    uint8_t signed_prefix[sizeof label - 1 + SAL_NONCE_LEN];
    uint8_t digest[SAL_SHA256_LEN];
    const size_t data_len = SAL_BATCH_HEADER + (size_t)app->batch_n * 6;
    packet[0] = SAL_MSG_BATCH;
    put32(packet + 1, app->seq);
    put32(packet + 5, (uint32_t)now); /* when the newest sample was read */
    packet[9] = (uint8_t)(SAL_SENSOR_RATE_CHZ >> 8);
    packet[10] = (uint8_t)SAL_SENSOR_RATE_CHZ;
    packet[11] = app->gap ? SAL_BATCH_GAP : 0;
    packet[12] = app->batch_n;
    memcpy(packet + 1 + SAL_BATCH_HEADER, app->samples, (size_t)app->batch_n * 6);
    memcpy(signed_prefix, label, sizeof label - 1);
    memcpy(signed_prefix + sizeof label - 1, app->nonce, SAL_NONCE_LEN);
    sal_hmac_sha256(app->key, sizeof app->key, signed_prefix, sizeof signed_prefix, packet + 1,
                    data_len, NULL, 0, digest);
    memcpy(packet + 1 + data_len, digest, SAL_BATCH_MAC);
    send(app, packet, 1 + data_len + SAL_BATCH_MAC);
    app->seq++;
    app->batch_n = 0;
    app->gap = false;
}

static void read_samples(sal_sensor_app_t *app, int64_t now)
{
    const sal_sensor_hal_t *h = &app->hal;
    uint8_t wr = 0, rd = 0, overflow = 0;
    if (!h->i2c_read(h->ctx, REG_FIFO_WR_PTR, &wr, 1) ||
        !h->i2c_read(h->ctx, REG_OVF_COUNTER, &overflow, 1) ||
        !h->i2c_read(h->ctx, REG_FIFO_RD_PTR, &rd, 1)) {
        app->sensor_ready = false; /* unplugged: start over */
        return;
    }
    if (overflow != 0) {
        app->gap = true;
        (void)h->i2c_write(h->ctx, REG_OVF_COUNTER, 0);
    }
    unsigned waiting = (unsigned)(wr - rd) & 0x1F; /* the FIFO holds 32 samples */
    if (waiting > MAX_SAMPLES_PER_POLL) {
        waiting = MAX_SAMPLES_PER_POLL;
    }
    while (waiting-- > 0) {
        uint8_t *slot = app->samples + (size_t)app->batch_n * 6;
        if (!h->i2c_read(h->ctx, REG_FIFO_DATA, slot, 6)) {
            app->sensor_ready = false;
            return;
        }
        slot[0] &= 0x03; /* 18 significant bits per channel */
        slot[3] &= 0x03;
        if (!app->streaming) {
            continue; /* keep the FIFO drained, send nothing */
        }
        if (++app->batch_n == SAL_SENSOR_BATCH) {
            send_batch(app, now);
        }
    }
}

void sal_sensor_app_poll(sal_sensor_app_t *app)
{
    const int64_t now = app->hal.now_ms(app->hal.ctx);
    if (!app->sensor_ready && now >= app->next_init) {
        app->next_init = now + INIT_RETRY_MS;
        app->sensor_ready = sensor_init(app);
        app->batch_n = 0;
        app->gap = true;
        const uint8_t fault = app->sensor_ready ? SAL_FAULT_NONE : SAL_FAULT_SENSOR_MISSING;
        if (app->fault != SAL_FAULT_STORAGE && app->fault != fault) {
            app->fault = fault;
            send_info(app);
        }
    }
    if (app->sensor_ready && now >= app->next_poll) {
        app->next_poll = now + POLL_PERIOD_MS;
        read_samples(app, now);
    }
    /* On: signed batches are flowing. Blinking: waiting for a key, a session or the sensor. */
    app->hal.set_led(app->hal.ctx, app->streaming && app->sensor_ready ? true
                                                                       : (now / 500) % 2 == 0);
}
