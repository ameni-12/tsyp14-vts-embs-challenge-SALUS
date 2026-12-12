// SALUS pulse sensor board: the hardware side of ../../core/sal_sensor_app.c on a classic
// ESP32 DevKit with a MAX30102 module.
//
// Wiring (see also the table in the project report):
//   MAX30102 VIN -> 3V3     MAX30102 GND -> GND
//   MAX30102 SDA -> GPIO 21 MAX30102 SCL -> GPIO 22      (INT not connected)
//   GPIO 2   the DevKit's own LED: on while signed batches flow, blinking while waiting.
//   GPIO 0   the DevKit's own BOOT button: held while a new key is sent.
//   USB      serial at 115200 to the laptop: signed sample batches out.
//
// Wi-Fi and Bluetooth are never started.
#include <Arduino.h>
#include <Preferences.h>
#include <Wire.h>

#include "esp_timer.h"

#include "sal_sensor_app.h"

static const int PIN_SDA = 21, PIN_SCL = 22, PIN_LED = 2, PIN_BOOT = 0;
static const char *const NVS_NAMESPACE = "salus", *const NVS_KEY = "sensor";

static Preferences prefs;
static sal_sensor_app_t app;

static int64_t now_ms(void *) { return esp_timer_get_time() / 1000; }

static void serial_write(void *, const uint8_t *data, size_t len) { Serial.write(data, len); }

static bool nv_load(void *, uint8_t *record, size_t len)
{
    return prefs.getBytesLength(NVS_KEY) == len && prefs.getBytes(NVS_KEY, record, len) == len;
}

static bool nv_store(void *, const uint8_t *record, size_t len)
{
    return prefs.putBytes(NVS_KEY, record, len) == len;
}

static bool i2c_write(void *, uint8_t reg, uint8_t value)
{
    Wire.beginTransmission((uint8_t)SAL_MAX30102_ADDR);
    Wire.write(reg);
    Wire.write(value);
    return Wire.endTransmission(true) == 0;
}

static bool i2c_read(void *, uint8_t reg, uint8_t *data, size_t len)
{
    Wire.beginTransmission((uint8_t)SAL_MAX30102_ADDR);
    Wire.write(reg);
    if (Wire.endTransmission(false) != 0) {
        return false;
    }
    const size_t got = Wire.requestFrom((uint16_t)SAL_MAX30102_ADDR, (uint8_t)len, true);
    for (size_t i = 0; i < got; i++) {
        const int value = Wire.read();
        if (i < len) {
            data[i] = (uint8_t)value;
        }
    }
    return got == len;
}

static bool boot_pressed(void *) { return digitalRead(PIN_BOOT) == LOW; }
static void set_led(void *, bool on) { digitalWrite(PIN_LED, on ? HIGH : LOW); }

void setup()
{
    pinMode(PIN_BOOT, INPUT_PULLUP);
    pinMode(PIN_LED, OUTPUT);
    Serial.begin(115200);
    Wire.begin(PIN_SDA, PIN_SCL, 400000);
    prefs.begin(NVS_NAMESPACE, false);

    sal_sensor_hal_t hal;
    hal.ctx = NULL;
    hal.now_ms = now_ms;
    hal.serial_write = serial_write;
    hal.nv_load = nv_load;
    hal.nv_store = nv_store;
    hal.i2c_write = i2c_write;
    hal.i2c_read = i2c_read;
    hal.boot_pressed = boot_pressed;
    hal.set_led = set_led;
    sal_sensor_app_init(&app, &hal);
}

void loop()
{
    uint8_t buf[64];
    int waiting = Serial.available();
    if (waiting > 0) {
        if (waiting > (int)sizeof buf) {
            waiting = sizeof buf;
        }
        const size_t got = Serial.readBytes(buf, (size_t)waiting);
        sal_sensor_app_rx(&app, buf, got);
    }
    sal_sensor_app_poll(&app);
    delay(2);
}
