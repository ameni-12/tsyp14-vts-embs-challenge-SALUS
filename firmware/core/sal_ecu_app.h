/* SALUS firmware: everything the ECU board does, written against a small hardware interface.
 *
 * The board sketch supplies the hooks (serial, clock, random numbers, flash storage, AES,
 * two buttons, two LEDs) and calls sal_ecu_app_poll() in its loop. The host simulator supplies
 * the same hooks over a pseudo-terminal, so this file is what the Python tests talk to.
 *
 * Safety rules kept here:
 *   - the brake command comes only from the ECU logic in sal_ecu.c;
 *   - the cancel input is read from a pin on this board and from nowhere else;
 *   - no DMS heartbeat for 300 ms lights the status LED and never brakes.
 */
#ifndef SAL_ECU_APP_H
#define SAL_ECU_APP_H

#include "sal_ecu.h"
#include "sal_link.h"

#ifdef __cplusplus
extern "C" {
#endif

#define SAL_ECU_NV_LEN 26

typedef struct {
    void *ctx;
    int64_t (*now_ms)(void *ctx);
    uint32_t (*random32)(void *ctx); /* from a hardware random generator */
    void (*serial_write)(void *ctx, const uint8_t *data, size_t len);
    /* One small record kept across power cycles. load returns false if none is stored. */
    bool (*nv_load)(void *ctx, uint8_t *record, size_t len);
    bool (*nv_store)(void *ctx, const uint8_t *record, size_t len);
    void (*aes_set_key)(void *ctx, const uint8_t key[16]);
    void (*aes_encrypt)(void *ctx, const uint8_t in[16], uint8_t out[16]);
    bool (*cancel_pressed)(void *ctx); /* the wired cancel button, raw level */
    bool (*boot_pressed)(void *ctx);   /* the BOOT button: physical presence for a new key */
    void (*set_leds)(void *ctx, bool status_led, bool brake_led);
} sal_ecu_hal_t;

typedef struct {
    sal_ecu_hal_t hal;
    sal_cmac_t mac;
    sal_ecu_t ecu;
    sal_link_rx_t rx;

    bool provisioned, running;
    uint8_t fault, refused;
    uint8_t kcv[SAL_KCV_LEN];
    uint16_t ack_trip, status_trip, request_trip; /* as stored in flash */

    bool cancel, cancel_raw;
    sal_ms_t cancel_since;
    bool have_vehicle;
    uint16_t speed_ckmh;
    int16_t steering_ddeg;
    uint8_t accel_pct, brake_pct;

    sal_ms_t next_vehicle, next_state, next_counts;
    uint8_t last_state[4];
} sal_ecu_app_t;

void sal_ecu_app_init(sal_ecu_app_t *app, const sal_ecu_hal_t *hal);
/* Bytes received on the serial line. */
void sal_ecu_app_rx(sal_ecu_app_t *app, const uint8_t *data, size_t len);
/* Call every millisecond or two. */
void sal_ecu_app_poll(sal_ecu_app_t *app);

#ifdef __cplusplus
}
#endif
#endif
