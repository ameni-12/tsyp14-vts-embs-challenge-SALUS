#include "sal_crypto.h"

#include <string.h>

/* --- helpers ----------------------------------------------------------------------------- */

bool sal_equal(const uint8_t *a, const uint8_t *b, size_t len)
{
    uint8_t diff = 0;
    for (size_t i = 0; i < len; i++) {
        diff |= (uint8_t)(a[i] ^ b[i]);
    }
    return diff == 0;
}

void sal_wipe(void *p, size_t len)
{
    volatile uint8_t *v = (volatile uint8_t *)p;
    while (len--) {
        *v++ = 0;
    }
}

/* --- AES-128 (FIPS 197), encryption only -------------------------------------------------- */

static const uint8_t SBOX[256] = {
    0x63, 0x7c, 0x77, 0x7b, 0xf2, 0x6b, 0x6f, 0xc5, 0x30, 0x01, 0x67, 0x2b, 0xfe, 0xd7, 0xab, 0x76,
    0xca, 0x82, 0xc9, 0x7d, 0xfa, 0x59, 0x47, 0xf0, 0xad, 0xd4, 0xa2, 0xaf, 0x9c, 0xa4, 0x72, 0xc0,
    0xb7, 0xfd, 0x93, 0x26, 0x36, 0x3f, 0xf7, 0xcc, 0x34, 0xa5, 0xe5, 0xf1, 0x71, 0xd8, 0x31, 0x15,
    0x04, 0xc7, 0x23, 0xc3, 0x18, 0x96, 0x05, 0x9a, 0x07, 0x12, 0x80, 0xe2, 0xeb, 0x27, 0xb2, 0x75,
    0x09, 0x83, 0x2c, 0x1a, 0x1b, 0x6e, 0x5a, 0xa0, 0x52, 0x3b, 0xd6, 0xb3, 0x29, 0xe3, 0x2f, 0x84,
    0x53, 0xd1, 0x00, 0xed, 0x20, 0xfc, 0xb1, 0x5b, 0x6a, 0xcb, 0xbe, 0x39, 0x4a, 0x4c, 0x58, 0xcf,
    0xd0, 0xef, 0xaa, 0xfb, 0x43, 0x4d, 0x33, 0x85, 0x45, 0xf9, 0x02, 0x7f, 0x50, 0x3c, 0x9f, 0xa8,
    0x51, 0xa3, 0x40, 0x8f, 0x92, 0x9d, 0x38, 0xf5, 0xbc, 0xb6, 0xda, 0x21, 0x10, 0xff, 0xf3, 0xd2,
    0xcd, 0x0c, 0x13, 0xec, 0x5f, 0x97, 0x44, 0x17, 0xc4, 0xa7, 0x7e, 0x3d, 0x64, 0x5d, 0x19, 0x73,
    0x60, 0x81, 0x4f, 0xdc, 0x22, 0x2a, 0x90, 0x88, 0x46, 0xee, 0xb8, 0x14, 0xde, 0x5e, 0x0b, 0xdb,
    0xe0, 0x32, 0x3a, 0x0a, 0x49, 0x06, 0x24, 0x5c, 0xc2, 0xd3, 0xac, 0x62, 0x91, 0x95, 0xe4, 0x79,
    0xe7, 0xc8, 0x37, 0x6d, 0x8d, 0xd5, 0x4e, 0xa9, 0x6c, 0x56, 0xf4, 0xea, 0x65, 0x7a, 0xae, 0x08,
    0xba, 0x78, 0x25, 0x2e, 0x1c, 0xa6, 0xb4, 0xc6, 0xe8, 0xdd, 0x74, 0x1f, 0x4b, 0xbd, 0x8b, 0x8a,
    0x70, 0x3e, 0xb5, 0x66, 0x48, 0x03, 0xf6, 0x0e, 0x61, 0x35, 0x57, 0xb9, 0x86, 0xc1, 0x1d, 0x9e,
    0xe1, 0xf8, 0x98, 0x11, 0x69, 0xd9, 0x8e, 0x94, 0x9b, 0x1e, 0x87, 0xe9, 0xce, 0x55, 0x28, 0xdf,
    0x8c, 0xa1, 0x89, 0x0d, 0xbf, 0xe6, 0x42, 0x68, 0x41, 0x99, 0x2d, 0x0f, 0xb0, 0x54, 0xbb, 0x16};

static uint8_t xtime(uint8_t x)
{
    return (uint8_t)((x << 1) ^ ((x & 0x80) ? 0x1b : 0x00));
}

void sal_aes128_set_key(sal_aes128_t *aes, const uint8_t key[16])
{
    uint8_t *rk = aes->round_keys;
    uint8_t rcon = 0x01;
    memcpy(rk, key, 16);
    for (size_t i = 16; i < 176; i += 4) {
        uint8_t t[4];
        memcpy(t, rk + i - 4, 4);
        if (i % 16 == 0) {
            const uint8_t first = t[0];
            t[0] = (uint8_t)(SBOX[t[1]] ^ rcon);
            t[1] = SBOX[t[2]];
            t[2] = SBOX[t[3]];
            t[3] = SBOX[first];
            rcon = xtime(rcon);
        }
        for (size_t j = 0; j < 4; j++) {
            rk[i + j] = (uint8_t)(rk[i + j - 16] ^ t[j]);
        }
    }
}

void sal_aes128_encrypt(void *ctx, const uint8_t in[SAL_BLOCK], uint8_t out[SAL_BLOCK])
{
    const uint8_t *rk = ((const sal_aes128_t *)ctx)->round_keys;
    uint8_t s[16];
    for (size_t i = 0; i < 16; i++) {
        s[i] = (uint8_t)(in[i] ^ rk[i]);
    }
    for (size_t round = 1; round <= 10; round++) {
        uint8_t t[16];
        for (size_t col = 0; col < 4; col++) { /* SubBytes and ShiftRows together */
            for (size_t row = 0; row < 4; row++) {
                t[4 * col + row] = SBOX[s[4 * ((col + row) % 4) + row]];
            }
        }
        if (round < 10) { /* MixColumns */
            for (size_t col = 0; col < 4; col++) {
                uint8_t *c = t + 4 * col;
                const uint8_t all = (uint8_t)(c[0] ^ c[1] ^ c[2] ^ c[3]);
                const uint8_t c0 = c[0];
                c[0] = (uint8_t)(c[0] ^ all ^ xtime((uint8_t)(c[0] ^ c[1])));
                c[1] = (uint8_t)(c[1] ^ all ^ xtime((uint8_t)(c[1] ^ c[2])));
                c[2] = (uint8_t)(c[2] ^ all ^ xtime((uint8_t)(c[2] ^ c[3])));
                c[3] = (uint8_t)(c[3] ^ all ^ xtime((uint8_t)(c[3] ^ c0)));
            }
        }
        for (size_t i = 0; i < 16; i++) {
            s[i] = (uint8_t)(t[i] ^ rk[16 * round + i]);
        }
    }
    memcpy(out, s, 16);
    sal_wipe(s, sizeof s);
}

/* --- AES-CMAC (RFC 4493) ------------------------------------------------------------------ */

static void double_block(const uint8_t in[SAL_BLOCK], uint8_t out[SAL_BLOCK])
{
    const uint8_t carry = (uint8_t)(in[0] >> 7);
    for (size_t i = 0; i < SAL_BLOCK - 1; i++) {
        out[i] = (uint8_t)((in[i] << 1) | (in[i + 1] >> 7));
    }
    /* Branch-free: the subkeys are secret. */
    out[SAL_BLOCK - 1] = (uint8_t)((in[SAL_BLOCK - 1] << 1) ^ (0x87 & (uint8_t)(0u - carry)));
}

void sal_cmac_init(sal_cmac_t *mac, sal_block_fn encrypt, void *ctx)
{
    uint8_t l[SAL_BLOCK] = {0};
    mac->encrypt = encrypt;
    mac->ctx = ctx;
    encrypt(ctx, l, l);
    double_block(l, mac->k1);
    double_block(mac->k1, mac->k2);
    sal_wipe(l, sizeof l);
}

void sal_cmac(const sal_cmac_t *mac, const uint8_t *msg, size_t len, uint8_t out[SAL_BLOCK])
{
    uint8_t x[SAL_BLOCK] = {0};
    uint8_t last[SAL_BLOCK] = {0};
    size_t blocks = (len + SAL_BLOCK - 1) / SAL_BLOCK;
    const bool complete = blocks > 0 && len % SAL_BLOCK == 0;
    if (blocks == 0) {
        blocks = 1;
    }
    for (size_t b = 0; b + 1 < blocks; b++) {
        for (size_t i = 0; i < SAL_BLOCK; i++) {
            x[i] ^= msg[b * SAL_BLOCK + i];
        }
        mac->encrypt(mac->ctx, x, x);
    }
    const size_t tail = len - (blocks - 1) * SAL_BLOCK;
    if (tail > 0) {
        memcpy(last, msg + (blocks - 1) * SAL_BLOCK, tail);
    }
    if (!complete) {
        last[tail] = 0x80;
    }
    const uint8_t *subkey = complete ? mac->k1 : mac->k2;
    for (size_t i = 0; i < SAL_BLOCK; i++) {
        x[i] ^= (uint8_t)(last[i] ^ subkey[i]);
    }
    mac->encrypt(mac->ctx, x, out);
    sal_wipe(x, sizeof x);
    sal_wipe(last, sizeof last);
}

bool sal_cmac_self_test(const sal_cmac_t *mac)
{
    /* RFC 4493 section 4, examples 1 (empty message) and 3 (40 bytes). */
    static const uint8_t msg[40] = {
        0x6b, 0xc1, 0xbe, 0xe2, 0x2e, 0x40, 0x9f, 0x96, 0xe9, 0x3d, 0x7e, 0x11, 0x73, 0x93,
        0x17, 0x2a, 0xae, 0x2d, 0x8a, 0x57, 0x1e, 0x03, 0xac, 0x9c, 0x9e, 0xb7, 0x6f, 0xac,
        0x45, 0xaf, 0x8e, 0x51, 0x30, 0xc8, 0x1c, 0x46, 0xa3, 0x5c, 0xe4, 0x11};
    static const uint8_t want_empty[16] = {0xbb, 0x1d, 0x69, 0x29, 0xe9, 0x59, 0x37, 0x28,
                                           0x7f, 0xa3, 0x7d, 0x12, 0x9b, 0x75, 0x67, 0x46};
    static const uint8_t want_40[16] = {0xdf, 0xa6, 0x67, 0x47, 0xde, 0x9a, 0xe6, 0x30,
                                        0x30, 0xca, 0x32, 0x61, 0x14, 0x97, 0xc8, 0x27};
    uint8_t got[16];
    sal_cmac(mac, msg, 0, got);
    bool ok = sal_equal(got, want_empty, 16);
    sal_cmac(mac, msg, sizeof msg, got);
    return ok && sal_equal(got, want_40, 16);
}

/* --- SHA-256 and HMAC --------------------------------------------------------------------- */

static const uint32_t K256[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};

typedef struct {
    uint32_t h[8];
    uint8_t buf[64];
    size_t used;
    uint64_t total;
} sha256_t;

static uint32_t rotr(uint32_t x, unsigned n)
{
    return (x >> n) | (x << (32 - n));
}

static void sha256_block(sha256_t *s, const uint8_t *p)
{
    uint32_t w[64];
    uint32_t v[8];
    for (size_t i = 0; i < 16; i++) {
        w[i] = ((uint32_t)p[4 * i] << 24) | ((uint32_t)p[4 * i + 1] << 16) |
               ((uint32_t)p[4 * i + 2] << 8) | p[4 * i + 3];
    }
    for (size_t i = 16; i < 64; i++) {
        const uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
        const uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    memcpy(v, s->h, sizeof v);
    for (size_t i = 0; i < 64; i++) {
        const uint32_t s1 = rotr(v[4], 6) ^ rotr(v[4], 11) ^ rotr(v[4], 25);
        const uint32_t ch = (v[4] & v[5]) ^ (~v[4] & v[6]);
        const uint32_t t1 = v[7] + s1 + ch + K256[i] + w[i];
        const uint32_t s0 = rotr(v[0], 2) ^ rotr(v[0], 13) ^ rotr(v[0], 22);
        const uint32_t maj = (v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]);
        memmove(v + 1, v, 7 * sizeof v[0]);
        v[4] += t1;
        v[0] = t1 + s0 + maj;
    }
    for (size_t i = 0; i < 8; i++) {
        s->h[i] += v[i];
    }
}

static void sha256_start(sha256_t *s)
{
    static const uint32_t init[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                                     0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    memcpy(s->h, init, sizeof init);
    s->used = 0;
    s->total = 0;
}

static void sha256_update(sha256_t *s, const uint8_t *p, size_t len)
{
    if (p == NULL) {
        return;
    }
    s->total += len;
    while (len > 0) {
        size_t take = 64 - s->used;
        if (take > len) {
            take = len;
        }
        memcpy(s->buf + s->used, p, take);
        s->used += take;
        p += take;
        len -= take;
        if (s->used == 64) {
            sha256_block(s, s->buf);
            s->used = 0;
        }
    }
}

static void sha256_finish(sha256_t *s, uint8_t out[SAL_SHA256_LEN])
{
    const uint64_t bits = s->total * 8;
    uint8_t pad[72] = {0x80};
    const size_t pad_len = (s->used < 56 ? 56 : 120) - s->used;
    for (size_t i = 0; i < 8; i++) {
        pad[pad_len + i] = (uint8_t)(bits >> (56 - 8 * i));
    }
    sha256_update(s, pad, pad_len + 8);
    for (size_t i = 0; i < 8; i++) {
        out[4 * i] = (uint8_t)(s->h[i] >> 24);
        out[4 * i + 1] = (uint8_t)(s->h[i] >> 16);
        out[4 * i + 2] = (uint8_t)(s->h[i] >> 8);
        out[4 * i + 3] = (uint8_t)s->h[i];
    }
    sal_wipe(s, sizeof *s);
}

void sal_sha256(const uint8_t *msg, size_t len, uint8_t out[SAL_SHA256_LEN])
{
    sha256_t s;
    sha256_start(&s);
    sha256_update(&s, msg, len);
    sha256_finish(&s, out);
}

void sal_hmac_sha256(const uint8_t *key, size_t key_len, const uint8_t *a, size_t a_len,
                     const uint8_t *b, size_t b_len, const uint8_t *c, size_t c_len,
                     uint8_t out[SAL_SHA256_LEN])
{
    uint8_t block[64] = {0};
    uint8_t inner[SAL_SHA256_LEN];
    sha256_t s;
    if (key_len > sizeof block) {
        sal_sha256(key, key_len, block);
    } else if (key_len > 0) {
        memcpy(block, key, key_len);
    }
    for (size_t i = 0; i < sizeof block; i++) {
        block[i] ^= 0x36;
    }
    sha256_start(&s);
    sha256_update(&s, block, sizeof block);
    sha256_update(&s, a, a_len);
    sha256_update(&s, b, b_len);
    sha256_update(&s, c, c_len);
    sha256_finish(&s, inner);
    for (size_t i = 0; i < sizeof block; i++) {
        block[i] ^= 0x36 ^ 0x5c;
    }
    sha256_start(&s);
    sha256_update(&s, block, sizeof block);
    sha256_update(&s, inner, sizeof inner);
    sha256_finish(&s, out);
    sal_wipe(block, sizeof block);
    sal_wipe(inner, sizeof inner);
}
