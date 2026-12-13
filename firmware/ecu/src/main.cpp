// SALUS ECU board: the hardware side of ../../core/sal_ecu_app.c on a classic ESP32 DevKit.
//
// Wiring (see also the table in the project report):
//   GPIO 27  cancel button to GND (internal pull-up, pressed = low). The only cancel input.
//   GPIO 25  status LED through 220-330 ohm to GND. Off: DMS heartbeat healthy. On: no DMS
//            heartbeat for 300 ms. 5 Hz: DMS locked out. 1 Hz: waiting for a key or for the
//            laptop. 10 Hz: self-test or storage fault.
//   GPIO 26  brake LED through 220-330 ohm to GND, lit while the ECU commands braking (optional).
//   GPIO 0   the DevKit's own BOOT button: held while a new key is sent.
//   USB      serial at 115200 to the laptop: sealed CAN frames in, acknowledgements out.
//
// Wi-Fi and Bluetooth are never started.
#include <Arduino.h>
#include <Preferences.h>

#include "bootloader_random.h"
#include "esp_timer.h"
#if __has_include("esp_random.h")
#include "esp_random.h"
#else
#include "esp_system.h"
#endif
#ifndef SAL_SOFT_AES
#include "mbedtls/aes.h"
#endif

#include "sal_ecu_app.h"

static const int PIN_CANCEL = 27, PIN_STATUS_LED = 25, PIN_BRAKE_LED = 26, PIN_BOOT = 0;
static const char *const NVS_NAMESPACE = "salus", *const NVS_KEY = "ecu";

static Preferences prefs;
static sal_ecu_app_t app;
static uint8_t nonce_seed[32];
static uint32_t nonce_counter;

static int64_t now_ms(void *) { return esp_timer_get_time() / 1000; }

// With the radio off esp_random() alone is not a true random source (ESP-IDF, "Random Number
// Generation"). The seed is drawn at boot with the SAR ADC entropy source enabled; each nonce
// is HMAC-SHA-256(seed, counter | esp_random()), so it is unpredictable without the seed.
static uint32_t random32(void *)
{
    uint8_t in[8], out[SAL_SHA256_LEN];
    uint32_t value = 0;
    while (value == 0) { // 0 means "no nonce" on the wire
        const uint32_t counter = ++nonce_counter, extra = esp_random();
        memcpy(in, &counter, 4);
        memcpy(in + 4, &extra, 4);
        sal_hmac_sha256(nonce_seed, sizeof nonce_seed, in, sizeof in, NULL, 0, NULL, 0, out);
        memcpy(&value, out, 4);
    }
    return value;
}

static void serial_write(void *, const uint8_t *data, size_t len) { Serial.write(data, len); }

static bool nv_load(void *, uint8_t *record, size_t len)
{
    return prefs.getBytesLength(NVS_KEY) == len && prefs.getBytes(NVS_KEY, record, len) == len;
}

static bool nv_store(void *, const uint8_t *record, size_t len)
{
    return prefs.putBytes(NVS_KEY, record, len) == len;
}

#ifdef SAL_SOFT_AES
static sal_aes128_t aes;
static void aes_set_key(void *, const uint8_t key[16]) { sal_aes128_set_key(&aes, key); }
static void aes_encrypt(void *, const uint8_t in[16], uint8_t out[16])
{
    sal_aes128_encrypt(&aes, in, out);
}
#else
// One AES block through mbedTLS, which uses the chip's AES hardware. CMAC itself is the
// portable code in sal_crypto.c: the mbedTLS CMAC module is an optional build switch that a
// sketch cannot turn on. The firmware checks the RFC 4493 examples at boot either way.
static mbedtls_aes_context aes;
static void aes_set_key(void *, const uint8_t key[16])
{
    mbedtls_aes_free(&aes);
    mbedtls_aes_init(&aes);
    mbedtls_aes_setkey_enc(&aes, key, 128);
}
static void aes_encrypt(void *, const uint8_t in[16], uint8_t out[16])
{
    if (mbedtls_aes_crypt_ecb(&aes, MBEDTLS_AES_ENCRYPT, in, out) != 0) {
        memset(out, 0, 16); // a wrong block fails every tag check: nothing is accepted
    }
}
#endif

static bool cancel_pressed(void *) { return digitalRead(PIN_CANCEL) == LOW; }
static bool boot_pressed(void *) { return digitalRead(PIN_BOOT) == LOW; }

static void set_leds(void *, bool status_led, bool brake_led)
{
    digitalWrite(PIN_STATUS_LED, status_led ? HIGH : LOW);
    digitalWrite(PIN_BRAKE_LED, brake_led ? HIGH : LOW);
}

void setup()
{
    pinMode(PIN_CANCEL, INPUT_PULLUP);
    pinMode(PIN_BOOT, INPUT_PULLUP);
    pinMode(PIN_STATUS_LED, OUTPUT);
    pinMode(PIN_BRAKE_LED, OUTPUT);
    // Power-up lamp check (added for the prototype): status LED 1 s, then brake LED 1 s, so a
    // wrongly wired LED is seen at once. The laptop retries its HELLO, so the delay is harmless.
    set_leds(NULL, true, false);
    delay(1000);
    set_leds(NULL, false, true);
    delay(1000);
    set_leds(NULL, true, false);
    Serial.setRxBufferSize(1024);
    Serial.begin(115200);
    prefs.begin(NVS_NAMESPACE, false);
#ifndef SAL_SOFT_AES
    mbedtls_aes_init(&aes);
#endif
    bootloader_random_enable();
    esp_fill_random(nonce_seed, sizeof nonce_seed);
    bootloader_random_disable();

    sal_ecu_hal_t hal;
    hal.ctx = NULL;
    hal.now_ms = now_ms;
    hal.random32 = random32;
    hal.serial_write = serial_write;
    hal.nv_load = nv_load;
    hal.nv_store = nv_store;
    hal.aes_set_key = aes_set_key;
    hal.aes_encrypt = aes_encrypt;
    hal.cancel_pressed = cancel_pressed;
    hal.boot_pressed = boot_pressed;
    hal.set_leds = set_leds;
    sal_ecu_app_init(&app, &hal);
}

void loop()
{
    uint8_t buf[128];
    int waiting = Serial.available();
    if (waiting > 0) {
        if (waiting > (int)sizeof buf) {
            waiting = sizeof buf;
        }
        const size_t got = Serial.readBytes(buf, (size_t)waiting);
        sal_ecu_app_rx(&app, buf, got);
    }
    sal_ecu_app_poll(&app);
    delay(1);
}
