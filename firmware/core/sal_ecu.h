/* SALUS firmware core: the ADAS ECU's decision on a stop request.
 *
 * A port of vehicle/ecu.py, check for check. The ECU trusts only what it authenticated and
 * timed itself: the tag and freshness of each frame, the ALERT and VERIFICATION states it
 * watched go by on its own clock, a nonce it drew, and the driver inputs it reads. Pure
 * logic: frames in, frames out, time passed in by the caller in milliseconds.
 *
 * Every function that can answer writes at most one MRM_ACK frame (CAN ID 0x0F1) to `out`
 * and returns true when it did.
 */
#ifndef SAL_ECU_H
#define SAL_ECU_H

#include "sal_proto.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Timing and limits: protocol/ids.py and vehicle/ecu.py, in milliseconds. */
#define SAL_ALERT_MS 1500
#define SAL_VERIFICATION_MS 2500
#define SAL_STATUS_PERIOD_MS 100
#define SAL_STATUS_TIMEOUT_MS 300
#define SAL_ACK_PERIOD_MS 100
#define SAL_NONCE_LIFETIME_MS 4000
#define SAL_SEQUENCE_TOLERANCE_MS (2 * SAL_STATUS_PERIOD_MS)
#define SAL_DRIVER_WINDOW_MS 1000
#define SAL_CANCEL_REPORT_MS 2000
#define SAL_FAILURE_WINDOW_MS 60000
#define SAL_MAX_FAILURES 3
#define SAL_DECEL_CAP_DMS2 25      /* 2.5 m/s^2 in units of 0.1 m/s^2 */
#define SAL_BRAKE_INPUT_PCT 5
#define SAL_ACCEL_RISE_INPUT_PCT 10
#define SAL_STEERING_INPUT_DDEG 50 /* 5.0 degrees, in tenths */
#define SAL_STANDSTILL_CKMH 5      /* 0.05 km/h, in hundredths */
#define SAL_DRIVER_HISTORY 128     /* samples kept; feed on_vehicle at 100 Hz or slower */

typedef enum {
    SAL_STATE_MONITORING = 0,
    SAL_STATE_SUSPECT,
    SAL_STATE_ALERT,
    SAL_STATE_VERIFICATION,
    SAL_STATE_MRM_REQUESTED,
    SAL_STATE_DECELERATING,
    SAL_STATE_STOPPED,
    SAL_STATE_DEGRADED,
    SAL_STATE_OVERRIDE,
} sal_system_state_t;

typedef enum { SAL_ACK_IDLE = 0, SAL_ACK_NONCE_ISSUED, SAL_ACK_ACCEPTED, SAL_ACK_REJECTED,
               SAL_ACK_DISTRUSTED } sal_ack_status_t;

typedef enum {
    SAL_REASON_OK = 0,
    SAL_REASON_BAD_TAG,
    SAL_REASON_STALE,
    SAL_REASON_BAD_PERMIT,
    SAL_REASON_NONCE_EXPIRED,
    SAL_REASON_SEQUENCE_NOT_OBSERVED,
    SAL_REASON_DRIVER_INPUT,
    SAL_REASON_DECEL_LIMIT,
    SAL_REASON_DISTRUSTED,
    SAL_REASON_DMS_LOST,
} sal_reason_t;

typedef enum { SAL_MRM_NONE = 0, SAL_MRM_DECELERATING, SAL_MRM_STOPPED,
               SAL_MRM_CANCELLED } sal_mrm_status_t;

/* Counters: request verdicts by reason code (indexes 0..9), then these. */
enum {
    SAL_COUNT_STATUS_BAD_TAG = 10,
    SAL_COUNT_STATUS_STALE,
    SAL_COUNT_STATUS_MALFORMED,
    SAL_COUNT_FRAME_TYPE, /* kept for layout parity; counted by the laptop bridge */
    SAL_COUNT_DMS_LOST,
    SAL_COUNT_CANCELLED,
    SAL_COUNT_N,
};

typedef int64_t sal_ms_t;

typedef struct {
    const sal_cmac_t *mac;
    uint32_t (*random32)(void *ctx); /* uniform 32 bits from a cryptographic generator */
    void *random_ctx;

    sal_receiver_t status_rx;
    sal_receiver_t request_rx;
    sal_sender_t ack_tx;
    bool rx_trip_changed; /* set when a receiver moved to a new trip: persist, then clear */
    bool ack_exhausted;   /* the ack counter ran out: restart with a new trip */

    /* The warning sequence as this ECU timed it. */
    bool has_alert_start, has_alert_ms, has_verification_start, has_verification_ms;
    sal_ms_t alert_start, alert_ms, verification_start, verification_ms;
    int previous_state; /* -1: none */
    bool has_last_status;
    sal_ms_t last_status;
    bool dms_lost;

    bool has_nonce;
    uint32_t nonce;
    sal_ms_t nonce_expiry;
    sal_ms_t failures[SAL_MAX_FAILURES];
    uint8_t failure_n;
    bool distrusted;

    uint8_t mrm_status;
    uint8_t decel_dms2;
    uint32_t accepted_nonce;
    bool has_answered; /* the last judged request and the answer it got */
    uint8_t answered_request[SAL_PAYLOAD_LEN];
    uint8_t answered_status, answered_reason;
    uint32_t answered_nonce;
    sal_ms_t cancel_report_until;

    struct {
        sal_ms_t t;
        uint8_t accel_pct;
        int16_t steering_ddeg;
    } history[SAL_DRIVER_HISTORY];
    uint16_t history_head, history_n;
    bool has_last_input;
    sal_ms_t last_input;

    sal_ms_t next_ack;
    uint32_t counts[SAL_COUNT_N];
} sal_ecu_t;

/* `ack_trip` must be higher than on any earlier run. The receivers start with no memory;
 * call sal_receiver_resume on status_rx / request_rx afterwards to resume from saved trips. */
void sal_ecu_init(sal_ecu_t *ecu, const sal_cmac_t *mac, uint16_t ack_trip,
                  uint32_t (*random32)(void *), void *random_ctx);

/* One frame off the bus. Frames with other CAN IDs are ignored. */
bool sal_ecu_on_frame(sal_ecu_t *ecu, sal_ms_t now, uint16_t can_id, const uint8_t *data,
                      size_t len, uint8_t out[SAL_FRAME_LEN]);
/* The signals the ECU reads itself. speed in 0.01 km/h, steering in 0.1 degree. */
bool sal_ecu_on_vehicle(sal_ecu_t *ecu, sal_ms_t now, uint16_t speed_ckmh, uint8_t accel_pct,
                        uint8_t brake_pct, int16_t steering_ddeg, bool cancel,
                        uint8_t out[SAL_FRAME_LEN]);
/* Call every 10 ms or so: timeouts and the 10 Hz answer during an event. */
bool sal_ecu_tick(sal_ecu_t *ecu, sal_ms_t now, uint8_t out[SAL_FRAME_LEN]);

/* The brake command: only this ECU may raise it. Deceleration in 0.1 m/s^2, already capped. */
bool sal_ecu_stop_active(const sal_ecu_t *ecu);
uint8_t sal_ecu_decel_dms2(const sal_ecu_t *ecu);
uint8_t sal_ecu_failure_count(sal_ecu_t *ecu, sal_ms_t now);

#ifdef __cplusplus
}
#endif
#endif
