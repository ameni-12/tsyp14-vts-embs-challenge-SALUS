#include "sal_link.h"

#include <string.h>

#include "sal_proto.h"

size_t sal_link_encode(const uint8_t *packet, size_t len, uint8_t *wire)
{
    uint8_t raw[SAL_LINK_MAX_PACKET + 2];
    if (len == 0 || len > SAL_LINK_MAX_PACKET) {
        return 0;
    }
    memcpy(raw, packet, len);
    const uint16_t crc = sal_crc16(packet, len);
    raw[len] = (uint8_t)(crc >> 8);
    raw[len + 1] = (uint8_t)crc;
    len += 2;

    size_t out = 0;
    wire[out++] = 0;
    size_t code_at = out++; /* where the length of the current zero-free run goes */
    uint8_t code = 1;
    for (size_t i = 0; i < len; i++) {
        if (raw[i] != 0) {
            wire[out++] = raw[i];
            code++;
        }
        if (raw[i] == 0 || code == 0xFF) {
            wire[code_at] = code;
            code = 1;
            if (raw[i] == 0 || i + 1 < len) {
                code_at = out++;
            } else {
                code_at = SIZE_MAX; /* a full run ended the packet: no further code byte */
            }
        }
    }
    if (code_at != SIZE_MAX) {
        wire[code_at] = code;
    }
    wire[out++] = 0;
    return out;
}

/* Undo COBS in place. Returns the decoded length, or 0 if the stuffing is malformed. */
static size_t unstuff(uint8_t *buf, size_t len)
{
    size_t in = 0, out = 0;
    while (in < len) {
        const uint8_t code = buf[in++];
        const size_t run = (size_t)code - 1;
        if (code == 0 || in + run > len) {
            return 0;
        }
        memmove(buf + out, buf + in, run);
        out += run;
        in += run;
        if (code != 0xFF && in < len) {
            buf[out++] = 0;
        }
    }
    return out;
}

size_t sal_link_feed(sal_link_rx_t *rx, uint8_t byte)
{
    if (byte != 0) {
        if (rx->used < sizeof rx->buf) {
            rx->buf[rx->used++] = byte;
        } else {
            rx->overflow = true; /* too long to be a packet: drop up to the next delimiter */
        }
        return 0;
    }
    const size_t used = rx->used;
    const bool overflow = rx->overflow;
    rx->used = 0;
    rx->overflow = false;
    if (used == 0) {
        return 0; /* two delimiters in a row */
    }
    const size_t len = overflow ? 0 : unstuff(rx->buf, used);
    if (len < 3 || len > SAL_LINK_MAX_PACKET + 2) {
        rx->dropped++;
        return 0;
    }
    const uint16_t crc = (uint16_t)(((uint16_t)rx->buf[len - 2] << 8) | rx->buf[len - 1]);
    if (crc != sal_crc16(rx->buf, len - 2)) {
        rx->dropped++;
        return 0;
    }
    return len - 2;
}
