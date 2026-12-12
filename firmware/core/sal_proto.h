/* SALUS firmware core: the 20-byte secured CAN frame and the one-use stop permit.
 *
 * A port of protocol/secure_frame.py and protocol/permit.py; the host tests replay vectors
 * made by that Python code. Frame layout:
 *
 *     payload 7 | CRC-16 2 | counter low 1 | trip low 1 | counter mid 1 | tag 8
 *
 * The tag is AES-CMAC over CAN ID (16 bits), payload, trip (16 bits) and counter (24 bits),
 * cut to 64 bits. A frame is accepted when its tag verifies for a (trip, counter) pair ahead
 * of the last pair accepted.
 */
#ifndef SAL_PROTO_H
#define SAL_PROTO_H

#include "sal_crypto.h"

#ifdef __cplusplus
extern "C" {
#endif

#define SAL_PAYLOAD_LEN 7
#define SAL_FRAME_LEN 20
#define SAL_TAG_LEN 8
#define SAL_MAX_TRIP 0xFFFFu
#define SAL_MAX_COUNTER 0xFFFFFFu

enum {
    SAL_ID_MRM_REQUEST = 0x0F0,
    SAL_ID_MRM_ACK = 0x0F1,
    SAL_ID_DMS_STATUS = 0x1A0,
};

typedef enum {
    SAL_OPEN_OK = 0,
    SAL_REJECT_LENGTH,
    SAL_REJECT_CRC,
    SAL_REJECT_TAG,
    SAL_REJECT_STALE,
} sal_open_t;

typedef struct {
    uint16_t can_id;
    uint16_t trip;    /* 1..65535, higher than on any earlier run */
    uint32_t counter; /* frames sealed so far on this trip */
} sal_sender_t;

typedef struct {
    uint16_t can_id;
    uint16_t last_trip; /* 0: nothing accepted yet */
    uint32_t last_counter;
} sal_receiver_t;

uint16_t sal_crc16(const uint8_t *data, size_t len);

/* Seal a payload. Returns false, writing nothing, once the 24-bit counter is used up. */
bool sal_seal(const sal_cmac_t *mac, sal_sender_t *tx, const uint8_t payload[SAL_PAYLOAD_LEN],
              uint8_t frame[SAL_FRAME_LEN]);

/* Start a receiver that treats everything up to and including `trip` as stale. */
void sal_receiver_resume(sal_receiver_t *rx, uint16_t can_id, uint16_t trip);

/* Open a frame. On SAL_OPEN_OK the payload is copied out and the receiver moves forward;
 * `*new_trip` (if not NULL) tells that the sender's trip changed, so the caller can persist it.
 * A rejected frame never changes the receiver. */
sal_open_t sal_open(const sal_cmac_t *mac, sal_receiver_t *rx, const uint8_t *frame, size_t len,
                    uint8_t payload[SAL_PAYLOAD_LEN], bool *new_trip);

/* First 4 bytes of AES-CMAC("permit" | nonce | request type | decel limit | inhibit). */
uint32_t sal_permit(const sal_cmac_t *mac, uint32_t nonce, uint8_t request_type,
                    uint8_t decel_limit_dms2, uint8_t accel_inhibit);
bool sal_permit_ok(const sal_cmac_t *mac, uint32_t permit, uint32_t nonce, uint8_t request_type,
                   uint8_t decel_limit_dms2, uint8_t accel_inhibit);

#ifdef __cplusplus
}
#endif
#endif
