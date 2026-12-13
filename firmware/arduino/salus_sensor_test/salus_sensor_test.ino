// SALUS sensor board wiring test (not the real firmware).
// MAX30102: VIN -> 3V3, GND -> GND, SDA -> GPIO 21, SCL -> GPIO 22.
// Same register settings as firmware/core/sal_sensor_app.c.
// Open the serial monitor (or Serial Plotter) at 115200.
#include <Arduino.h>
#include <Wire.h>

const int PIN_SDA = 21, PIN_SCL = 22, PIN_LED = 2;
const uint8_t ADDR = 0x57;
enum : uint8_t {
    REG_FIFO_WR_PTR = 0x04, REG_OVF_COUNTER = 0x05, REG_FIFO_RD_PTR = 0x06,
    REG_FIFO_DATA = 0x07, REG_FIFO_CONFIG = 0x08, REG_MODE_CONFIG = 0x09,
    REG_SPO2_CONFIG = 0x0A, REG_LED1_PA = 0x0C, REG_LED2_PA = 0x0D, REG_PART_ID = 0xFF,
};

bool writeReg(uint8_t reg, uint8_t val) {
    Wire.beginTransmission(ADDR);
    Wire.write(reg);
    Wire.write(val);
    return Wire.endTransmission() == 0;
}

bool readRegs(uint8_t reg, uint8_t *buf, size_t n) {
    Wire.beginTransmission(ADDR);
    Wire.write(reg);
    if (Wire.endTransmission(false) != 0) return false;
    if (Wire.requestFrom((int)ADDR, (int)n) != (int)n) return false;
    for (size_t i = 0; i < n; i++) buf[i] = Wire.read();
    return true;
}

void fail(const char *msg) {
    Serial.println(msg);
    while (true) {  // fast blink = failure
        digitalWrite(PIN_LED, !digitalRead(PIN_LED));
        delay(100);
    }
}

void setup() {
    Serial.begin(115200);
    delay(500);
    pinMode(PIN_LED, OUTPUT);
    Wire.begin(PIN_SDA, PIN_SCL, 400000);
    Serial.println("\n=== SALUS sensor board test ===");

    Serial.println("Step 1: I2C scan");
    int found = 0;
    for (uint8_t a = 1; a < 127; a++) {
        Wire.beginTransmission(a);
        if (Wire.endTransmission() == 0) {
            Serial.printf("  device at 0x%02X\n", a);
            found++;
        }
    }
    if (found == 0) fail("  nothing found: check SDA=21, SCL=22, VIN=3V3, GND");

    uint8_t id = 0;
    if (!readRegs(REG_PART_ID, &id, 1)) fail("Step 2: no answer at 0x57");
    Serial.printf("Step 2: part ID 0x%02X %s\n", id, id == 0x15 ? "(MAX30102 OK)" : "(expected 0x15!)");
    if (id != 0x15) fail("  wrong chip or bad wiring");

    writeReg(REG_MODE_CONFIG, 0x40);  // reset
    delay(10);
    bool ok = writeReg(REG_FIFO_CONFIG, 0x50)     // average 4, rollover
           && writeReg(REG_SPO2_CONFIG, 0x27)     // 4096 nA, 100 Hz, 18 bit
           && writeReg(REG_LED1_PA, 0x24)         // red 7.2 mA
           && writeReg(REG_LED2_PA, 0x24)         // IR 7.2 mA
           && writeReg(REG_FIFO_WR_PTR, 0) && writeReg(REG_OVF_COUNTER, 0)
           && writeReg(REG_FIFO_RD_PTR, 0)
           && writeReg(REG_MODE_CONFIG, 0x03);    // red + IR
    if (!ok) fail("Step 3: configuration failed");
    Serial.println("Step 3: configured. Put a finger on the sensor.");
    Serial.println("Open Tools > Serial Plotter to see the pulse wave");
    digitalWrite(PIN_LED, HIGH);
}

void loop() {
    uint8_t wr, rd;
    if (!readRegs(REG_FIFO_WR_PTR, &wr, 1) || !readRegs(REG_FIFO_RD_PTR, &rd, 1)) {
        Serial.println("read error");
        delay(500);
        return;
    }
    unsigned waiting = (unsigned)(wr - rd) & 0x1F;
    static unsigned long lastPrint = 0;
    for (unsigned i = 0; i < waiting; i++) {
        uint8_t s[6];
        if (!readRegs(REG_FIFO_DATA, s, 6)) return;
        uint32_t red = ((uint32_t)(s[0] & 0x03) << 16) | (s[1] << 8) | s[2];
        uint32_t ir  = ((uint32_t)(s[3] & 0x03) << 16) | (s[4] << 8) | s[5];
        if (millis() - lastPrint >= 40) {  // ~25 lines per second
            Serial.printf("red:%lu ir:%lu\n", (unsigned long)red, (unsigned long)ir);
            lastPrint = millis();
        }
    }
    delay(10);
}
