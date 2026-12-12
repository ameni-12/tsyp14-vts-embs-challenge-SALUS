/* SALUS firmware core: packets over a USB serial line, and the messages both boards speak.
 *
 * A packet is `type (1) | body`. On the wire it is
 *
 *     0x00 | COBS(type | body | CRC-16 of type and body, big endian) | 0x00
 *
 * COBS removes every zero byte from the packet, so a zero can only be a delimiter: after
 * garbage (a boot message, a dropped byte) the receiver is back in step at the next zero.
 * The receive buffer is fixed; a longer run of bytes is dropped whole. The CRC catches line
 * errors only. Authenticity comes from what the packets carry: CMAC-tagged CAN frames for the
 * ECU board, HMAC-signed sample batches from the sensor board.
 */
#ifndef SAL_LINK_H
#define SAL_LINK_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SAL_LINK_MAX_PACKET 160                       /* type + body */
#define SAL_LINK_MAX_WIRE (SAL_LINK_MAX_PACKET + 2 + 2 + 2)

#define SAL_PROTO_VERSION 1

/* Laptop -> board. */
enum {
    SAL_MSG_HELLO = 0x01,     /* (empty)                 -> the board answers INFO */
    SAL_MSG_PROVISION = 0x02, /* key (16 ECU, 32 sensor) -> stored if the board has none, or
                                                            while BOOT is held; answers INFO */
    SAL_MSG_START = 0x03,     /* ECU: ack trip (2) | status trip floor (2) | request floor (2) */
                              /* refused while the ECU is stopping the car or has locked
                                 the DMS out; otherwise it (re)starts the ECU on that trip */
    SAL_MSG_CAN_IN = 0x04,    /* ECU: CAN ID (2) | data (0..64, as it was on the bus) */
    SAL_MSG_VEHICLE = 0x05,   /* ECU: speed 0.01 km/h (2) | steering 0.1 deg (2, signed) |
                                      accelerator % (1) | brake % (1) */
    SAL_MSG_STREAM = 0x11,    /* sensor: session nonce (8) */
};

/* Board -> laptop. */
enum {
    SAL_MSG_INFO = 0x81,    /* version | board | flags | key check (3) | ack trip (2) |
                               status trip (2) | request trip (2) | fault | refused */
    SAL_MSG_CAN_OUT = 0x84, /* ECU: CAN ID (2) | data (20) */
    SAL_MSG_STATE = 0x85,   /* ECU: flags | decel 0.1 m/s^2 | MRM status | failure count */
    SAL_MSG_COUNTS = 0x86,  /* ECU: 16 counters (2 each, saturating) */
    SAL_MSG_BATCH = 0x91,   /* sensor: seq (4) | board ms (4) | rate 0.01 Hz (2) | flags | n |
                               n x (red (3) | infrared (3)) | HMAC (16) */
};

#define SAL_INFO_LEN 14
enum { SAL_BOARD_ECU = 1, SAL_BOARD_SENSOR = 2 };
enum { SAL_INFO_PROVISIONED = 1, SAL_INFO_RUNNING = 2, SAL_INFO_BOOT_HELD = 4 };
enum { SAL_FAULT_NONE = 0, SAL_FAULT_SELF_TEST = 1, SAL_FAULT_STORAGE = 2,
       SAL_FAULT_SENSOR_MISSING = 3 };
enum { SAL_REFUSED_NONE = 0, SAL_REFUSED_HOLD_BOOT = 1, SAL_REFUSED_NO_KEY = 2,
       SAL_REFUSED_OLD_TRIP = 3, SAL_REFUSED_RUNNING = 4, SAL_REFUSED_FAULT = 5,
       SAL_REFUSED_BAD_LENGTH = 6 };
enum { SAL_STATE_STOP_ACTIVE = 1, SAL_STATE_CANCEL = 2, SAL_STATE_DMS_LOST = 4,
       SAL_STATE_DISTRUSTED = 8, SAL_STATE_DMS_SEEN = 16 };
enum { SAL_BATCH_GAP = 1 }; /* samples were lost before this batch */

#define SAL_CAN_MAX_DATA 64
#define SAL_KCV_LEN 3
#define SAL_KCV_LABEL "salus-kcv"
#define SAL_BATCH_LABEL "salus-ppg1"
#define SAL_BATCH_HEADER 12
#define SAL_BATCH_MAC 16
#define SAL_BATCH_MAX_SAMPLES 16
#define SAL_NONCE_LEN 8

/* Wrap a packet for the wire. Returns the number of bytes written to `wire` (at most
 * SAL_LINK_MAX_WIRE), or 0 if the packet is empty or too long. */
size_t sal_link_encode(const uint8_t *packet, size_t len, uint8_t *wire);

typedef struct {
    uint8_t buf[SAL_LINK_MAX_PACKET + 2 + 2];
    uint16_t used;
    bool overflow;
    uint32_t dropped; /* runs of bytes that were not a valid packet */
} sal_link_rx_t;

/* Feed one received byte. Returns the packet length when `rx->buf` now holds a whole, intact
 * packet (type first), otherwise 0. The packet stays valid until the next call. */
size_t sal_link_feed(sal_link_rx_t *rx, uint8_t byte);

#ifdef __cplusplus
}
#endif
#endif
