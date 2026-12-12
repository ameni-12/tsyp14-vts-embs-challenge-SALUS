/* SALUS firmware: everything the pulse sensor board does, against a small hardware interface.
 *
 * It reads a MAX30102 (red and infrared reflectance, 18 bits, 25 samples a second) over I2C
 * and sends the samples in numbered, timestamped batches, each signed with HMAC-SHA-256 under
 * a key only this board and the DMS hold. The laptop opens a session by sending a random
 * nonce; the nonce is part of every signature, so a recording of an earlier session does not
 * verify. Raw pulse samples leave the board over the USB cable only.
 */
#ifndef SAL_SENSOR_APP_H
#define SAL_SENSOR_APP_H

#include "sal_crypto.h"
#include "sal_link.h"

#ifdef __cplusplus
extern "C" {
#endif

#define SAL_SENSOR_KEY_LEN 32
#define SAL_SENSOR_NV_LEN (2 + SAL_SENSOR_KEY_LEN + 2)
#define SAL_SENSOR_RATE_CHZ 2500 /* 100 samples/s averaged by 4 in the sensor */
#define SAL_SENSOR_BATCH 5       /* samples per batch: one batch every 200 ms */
#define SAL_MAX30102_ADDR 0x57

typedef struct {
    void *ctx;
    int64_t (*now_ms)(void *ctx);
    void (*serial_write)(void *ctx, const uint8_t *data, size_t len);
    bool (*nv_load)(void *ctx, uint8_t *record, size_t len);
    bool (*nv_store)(void *ctx, const uint8_t *record, size_t len);
    /* I2C to the MAX30102. Both return false if the sensor did not acknowledge. */
    bool (*i2c_write)(void *ctx, uint8_t reg, uint8_t value);
    bool (*i2c_read)(void *ctx, uint8_t reg, uint8_t *data, size_t len);
    bool (*boot_pressed)(void *ctx);
    void (*set_led)(void *ctx, bool on);
} sal_sensor_hal_t;

typedef struct {
    sal_sensor_hal_t hal;
    sal_link_rx_t rx;
    uint8_t key[SAL_SENSOR_KEY_LEN];
    uint8_t kcv[SAL_KCV_LEN];
    bool provisioned, streaming, sensor_ready, gap;
    uint8_t fault, refused;
    uint8_t nonce[SAL_NONCE_LEN];
    uint32_t seq;
    uint8_t samples[SAL_SENSOR_BATCH * 6];
    uint8_t batch_n;
    int64_t next_poll, next_init;
} sal_sensor_app_t;

void sal_sensor_app_init(sal_sensor_app_t *app, const sal_sensor_hal_t *hal);
void sal_sensor_app_rx(sal_sensor_app_t *app, const uint8_t *data, size_t len);
/* Call every few milliseconds. */
void sal_sensor_app_poll(sal_sensor_app_t *app);

#ifdef __cplusplus
}
#endif
#endif
