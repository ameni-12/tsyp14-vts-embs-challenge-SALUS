#ifndef STUB_MBEDTLS_AES_H
#define STUB_MBEDTLS_AES_H
#define MBEDTLS_AES_ENCRYPT 1
typedef struct mbedtls_aes_context { int opaque; } mbedtls_aes_context;
extern "C" {
void mbedtls_aes_init(mbedtls_aes_context *ctx);
void mbedtls_aes_free(mbedtls_aes_context *ctx);
int mbedtls_aes_setkey_enc(mbedtls_aes_context *ctx, const unsigned char *key,
                           unsigned int keybits);
int mbedtls_aes_crypt_ecb(mbedtls_aes_context *ctx, int mode, const unsigned char input[16],
                          unsigned char output[16]);
}
#endif
