/* SALUS firmware core: AES-CMAC (RFC 4493) and HMAC-SHA-256 (RFC 2104 / FIPS 180-4).
 *
 * Portable C99, no dependency on Arduino or ESP-IDF, so the same code runs in the host tests.
 * CMAC is written over a one-block AES encryption hook: the board plugs in the ESP32's AES
 * (mbedTLS, hardware accelerated), the host tests plug in the small AES-128 below. Whether
 * mbedTLS was built with its own CMAC module is a build option, so it is not relied on.
 */
#ifndef SAL_CRYPTO_H
#define SAL_CRYPTO_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SAL_BLOCK 16
#define SAL_SHA256_LEN 32

/* Encrypt one 16-byte block under the key bound to `ctx`. `in` and `out` may be the same. */
typedef void (*sal_block_fn)(void *ctx, const uint8_t in[SAL_BLOCK], uint8_t out[SAL_BLOCK]);

typedef struct {
    sal_block_fn encrypt;
    void *ctx;
    uint8_t k1[SAL_BLOCK];
    uint8_t k2[SAL_BLOCK];
} sal_cmac_t;

/* Derive the two CMAC subkeys. The key itself stays inside `ctx`. */
void sal_cmac_init(sal_cmac_t *mac, sal_block_fn encrypt, void *ctx);
void sal_cmac(const sal_cmac_t *mac, const uint8_t *msg, size_t len, uint8_t out[SAL_BLOCK]);
/* Known-answer test (RFC 4493 examples). `mac` must be initialised with the RFC key
 * 2b7e1516 28aed2a6 abf71588 09cf4f3c. */
bool sal_cmac_self_test(const sal_cmac_t *mac);

/* Portable AES-128, encryption only. */
typedef struct {
    uint8_t round_keys[176];
} sal_aes128_t;

void sal_aes128_set_key(sal_aes128_t *aes, const uint8_t key[16]);
void sal_aes128_encrypt(void *aes, const uint8_t in[SAL_BLOCK], uint8_t out[SAL_BLOCK]);

void sal_sha256(const uint8_t *msg, size_t len, uint8_t out[SAL_SHA256_LEN]);
/* HMAC-SHA-256 over the concatenation of up to three parts (a NULL part is skipped). */
void sal_hmac_sha256(const uint8_t *key, size_t key_len, const uint8_t *a, size_t a_len,
                     const uint8_t *b, size_t b_len, const uint8_t *c, size_t c_len,
                     uint8_t out[SAL_SHA256_LEN]);

/* Compare without an early exit, so timing does not tell how many bytes matched. */
bool sal_equal(const uint8_t *a, const uint8_t *b, size_t len);
/* Overwrite secrets in a way the compiler may not remove. */
void sal_wipe(void *p, size_t len);

#ifdef __cplusplus
}
#endif
#endif
