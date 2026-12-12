/* Replays the vectors written by tests/firmware/firmware_vectors.py against the C core.
 * Usage: test_vectors FILE. Exits non-zero at the first mismatch, naming the line. */
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sal_ecu.h"

#define MAX_TOKENS 80
#define MAX_BYTES 256

static long line_no;
static long checks;

static void fail(const char *what)
{
    fprintf(stderr, "vectors: line %ld: %s\n", line_no, what);
    exit(1);
}

static size_t unhex(const char *text, uint8_t *out, size_t max)
{
    if (strcmp(text, "-") == 0) {
        return 0;
    }
    const size_t len = strlen(text) / 2;
    if (strlen(text) % 2 != 0 || len > max) {
        fail("bad hex field");
    }
    for (size_t i = 0; i < len; i++) {
        unsigned byte;
        if (sscanf(text + 2 * i, "%2x", &byte) != 1) {
            fail("bad hex digit");
        }
        out[i] = (uint8_t)byte;
    }
    return len;
}

static void expect_bytes(const uint8_t *got, const char *want_hex, size_t len, const char *what)
{
    uint8_t want[MAX_BYTES];
    if (unhex(want_hex, want, sizeof want) != len || memcmp(got, want, len) != 0) {
        fprintf(stderr, "got ");
        for (size_t i = 0; i < len; i++) {
            fprintf(stderr, "%02x", got[i]);
        }
        fprintf(stderr, "\nwant %s\n", want_hex);
        fail(what);
    }
    checks++;
}

static void expect_num(long long got, const char *want, const char *what)
{
    if (got != strtoll(want, NULL, 10)) {
        fprintf(stderr, "got %lld want %s\n", got, want);
        fail(what);
    }
    checks++;
}

/* The nonces the ECU will draw, in order. */
static uint32_t rng_queue[128];
static size_t rng_n, rng_at;

static uint32_t next_random(void *ctx)
{
    (void)ctx;
    if (rng_at >= rng_n) {
        fail("the ECU drew more nonces than the trace provides");
    }
    return rng_queue[rng_at++];
}

static const char *const OPEN_NAMES[] = {"ok", "length", "crc", "tag", "stale"};

int main(int argc, char **argv)
{
    static char line[8192];
    sal_aes128_t aes;
    sal_cmac_t mac;
    sal_ecu_t ecu;
    uint8_t out[SAL_FRAME_LEN];
    bool sent = false, have_ecu = false;
    sal_ms_t now = 0;
    if (argc != 2) {
        fprintf(stderr, "usage: %s VECTOR_FILE\n", argv[0]);
        return 2;
    }
    FILE *file = fopen(argv[1], "r");
    if (file == NULL) {
        perror(argv[1]);
        return 2;
    }
    while (fgets(line, sizeof line, file) != NULL) {
        char *tok[MAX_TOKENS];
        int n = 0;
        uint8_t a[MAX_BYTES], b[MAX_BYTES], c[MAX_BYTES];
        line_no++;
        for (char *t = strtok(line, " \n"); t != NULL && n < MAX_TOKENS; t = strtok(NULL, " \n")) {
            tok[n++] = t;
        }
        if (n == 0) {
            continue;
        }
        const char *kind = tok[0];
        if (strcmp(kind, "key") == 0 && n == 2) {
            if (unhex(tok[1], a, sizeof a) != 16) {
                fail("key must be 16 bytes");
            }
            sal_aes128_set_key(&aes, a);
            sal_cmac_init(&mac, sal_aes128_encrypt, &aes);
            if (!sal_cmac_self_test(&mac)) {
                fail("CMAC known-answer test");
            }
            checks++;
        } else if (strcmp(kind, "cmac") == 0 && n == 3) {
            const size_t len = unhex(tok[1], a, sizeof a);
            sal_cmac(&mac, a, len, b);
            expect_bytes(b, tok[2], 16, "cmac");
        } else if (strcmp(kind, "crc") == 0 && n == 3) {
            const size_t len = unhex(tok[1], a, sizeof a);
            const uint16_t crc = sal_crc16(a, len);
            b[0] = (uint8_t)(crc >> 8);
            b[1] = (uint8_t)crc;
            expect_bytes(b, tok[2], 2, "crc");
        } else if (strcmp(kind, "sha256") == 0 && n == 3) {
            const size_t len = unhex(tok[1], a, sizeof a);
            sal_sha256(a, len, b);
            expect_bytes(b, tok[2], 32, "sha256");
        } else if (strcmp(kind, "hmac") == 0 && n == 4) {
            const size_t key_len = unhex(tok[1], a, sizeof a);
            const size_t len = unhex(tok[2], b, sizeof b);
            /* split the message in three to exercise the multi-part interface */
            sal_hmac_sha256(a, key_len, b, len / 3, b + len / 3, len / 3, b + 2 * (len / 3),
                            len - 2 * (len / 3), c);
            expect_bytes(c, tok[3], 32, "hmac");
        } else if (strcmp(kind, "permit") == 0 && n == 6) {
            const uint32_t nonce = (uint32_t)strtoul(tok[1], NULL, 10);
            const uint8_t rtype = (uint8_t)atoi(tok[2]), decel = (uint8_t)atoi(tok[3]);
            const uint8_t inhibit = (uint8_t)atoi(tok[4]);
            const uint32_t permit = sal_permit(&mac, nonce, rtype, decel, inhibit);
            expect_num(permit, tok[5], "permit");
            if (!sal_permit_ok(&mac, permit, nonce, rtype, decel, inhibit) ||
                sal_permit_ok(&mac, permit ^ 1u, nonce, rtype, decel, inhibit) ||
                sal_permit_ok(&mac, permit, nonce + 1, rtype, decel, inhibit)) {
                fail("permit check");
            }
        } else if (strcmp(kind, "seal") == 0 && n == 6) {
            sal_sender_t tx = {(uint16_t)strtoul(tok[1], NULL, 16), (uint16_t)atoi(tok[2]),
                               (uint32_t)strtoul(tok[3], NULL, 10)};
            if (unhex(tok[4], a, sizeof a) != SAL_PAYLOAD_LEN || !sal_seal(&mac, &tx, a, b)) {
                fail("seal");
            }
            expect_bytes(b, tok[5], SAL_FRAME_LEN, "sealed frame");
        } else if (strcmp(kind, "open") == 0 && n == 8) {
            sal_receiver_t rx = {(uint16_t)strtoul(tok[1], NULL, 16), (uint16_t)atoi(tok[2]),
                                 (uint32_t)strtoul(tok[3], NULL, 10)};
            const uint16_t trip_before = rx.last_trip;
            const size_t len = unhex(tok[4], a, sizeof a);
            bool new_trip = false;
            memset(b, 0xEE, sizeof b);
            const sal_open_t got = sal_open(&mac, &rx, a, len, b, &new_trip);
            if (strcmp(OPEN_NAMES[got], tok[5]) != 0) {
                fprintf(stderr, "got %s want %s\n", OPEN_NAMES[got], tok[5]);
                fail("open verdict");
            }
            expect_num(rx.last_trip, tok[6], "receiver trip after open");
            expect_num(rx.last_counter, tok[7], "receiver counter after open");
            if (got == SAL_OPEN_OK ? memcmp(a, b, SAL_PAYLOAD_LEN) != 0 : b[0] != 0xEE) {
                fail("payload handed out wrongly");
            }
            if (new_trip != (rx.last_trip != trip_before)) {
                fail("new-trip flag");
            }
        } else if (strcmp(kind, "ecu_new") == 0 && n == 6) {
            sal_ecu_init(&ecu, &mac, (uint16_t)atoi(tok[1]), next_random, NULL);
            ecu.status_rx.last_trip = (uint16_t)atoi(tok[2]);
            ecu.status_rx.last_counter = (uint32_t)strtoul(tok[3], NULL, 10);
            ecu.request_rx.last_trip = (uint16_t)atoi(tok[4]);
            ecu.request_rx.last_counter = (uint32_t)strtoul(tok[5], NULL, 10);
            rng_n = rng_at = 0;
            have_ecu = true;
        } else if (strcmp(kind, "rng") == 0) {
            for (int i = 1; i < n && rng_n < 128; i++) {
                rng_queue[rng_n++] = (uint32_t)strtoul(tok[i], NULL, 10);
            }
        } else if (!have_ecu) {
            fail("unknown line, or an ECU step before ecu_new");
        } else if (strcmp(kind, "frame") == 0 && n == 4) {
            now = strtoll(tok[1], NULL, 10);
            const size_t len = unhex(tok[3], a, sizeof a);
            sent = sal_ecu_on_frame(&ecu, now, (uint16_t)strtoul(tok[2], NULL, 16), a, len, out);
        } else if (strcmp(kind, "veh") == 0 && n == 7) {
            now = strtoll(tok[1], NULL, 10);
            sent = sal_ecu_on_vehicle(&ecu, now, (uint16_t)atoi(tok[2]), (uint8_t)atoi(tok[3]),
                                      (uint8_t)atoi(tok[4]), (int16_t)atoi(tok[5]),
                                      atoi(tok[6]) != 0, out);
        } else if (strcmp(kind, "tick") == 0 && n == 2) {
            now = strtoll(tok[1], NULL, 10);
            sent = sal_ecu_tick(&ecu, now, out);
        } else if (strcmp(kind, "out") == 0 && n == 2) {
            if (sent != (strcmp(tok[1], "-") != 0)) {
                fail(sent ? "the ECU answered where Python stayed silent"
                          : "the ECU stayed silent where Python answered");
            }
            if (sent) {
                expect_bytes(out, tok[1], SAL_FRAME_LEN, "answer frame");
            }
        } else if (strcmp(kind, "state") == 0 && n == 8) {
            expect_num(ecu.mrm_status, tok[1], "mrm_status");
            expect_num(sal_ecu_stop_active(&ecu), tok[2], "stop active");
            expect_num(sal_ecu_decel_dms2(&ecu), tok[3], "deceleration");
            expect_num(ecu.distrusted, tok[4], "distrusted");
            expect_num(ecu.dms_lost, tok[5], "dms_lost");
            expect_num(sal_ecu_failure_count(&ecu, now), tok[6], "failure count");
            expect_num(ecu.has_last_status, tok[7], "dms_seen");
        } else if (strcmp(kind, "counts") == 0 && n == 1 + SAL_COUNT_N) {
            for (int i = 0; i < SAL_COUNT_N; i++) {
                expect_num(ecu.counts[i], tok[1 + i], "counter");
            }
        } else {
            fail("unknown or malformed line");
        }
    }
    fclose(file);
    printf("vectors: %ld checks passed\n", checks);
    return checks > 0 ? 0 : 1;
}
