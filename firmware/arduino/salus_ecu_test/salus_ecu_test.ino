// SALUS ECU board wiring test (not the real firmware).
// Button GPIO 27 -> GND, status LED GPIO 25, brake LED GPIO 26.
// Open the serial monitor at 115200.
#include <Arduino.h>

const int PIN_CANCEL = 27, PIN_STATUS_LED = 25, PIN_BRAKE_LED = 26;

void setup() {
    Serial.begin(115200);
    delay(500);
    pinMode(PIN_CANCEL, INPUT_PULLUP);
    pinMode(PIN_STATUS_LED, OUTPUT);
    pinMode(PIN_BRAKE_LED, OUTPUT);

    Serial.println("\n=== SALUS ECU board test ===");
    Serial.println("Step 1: LED check, each LED blinks 3 times");
    for (int i = 0; i < 3; i++) {
        digitalWrite(PIN_STATUS_LED, HIGH); delay(250);
        digitalWrite(PIN_STATUS_LED, LOW);  delay(250);
    }
    Serial.println("  status LED (GPIO 25) done");
    for (int i = 0; i < 3; i++) {
        digitalWrite(PIN_BRAKE_LED, HIGH); delay(250);
        digitalWrite(PIN_BRAKE_LED, LOW);  delay(250);
    }
    Serial.println("  brake LED (GPIO 26) done");
    Serial.println("Step 2: press the cancel button.");
    Serial.println("  status LED blinks 1 Hz while waiting, brake LED lights while pressed");
}

void loop() {
    static bool last = false;
    static unsigned presses = 0;
    bool pressed = digitalRead(PIN_CANCEL) == LOW;

    digitalWrite(PIN_BRAKE_LED, pressed ? HIGH : LOW);
    digitalWrite(PIN_STATUS_LED, (millis() / 500) % 2);

    if (pressed != last) {
        delay(20);  // debounce
        if ((digitalRead(PIN_CANCEL) == LOW) == pressed) {
            if (pressed) presses++;
            Serial.printf("button %s (presses: %u)\n", pressed ? "PRESSED" : "released", presses);
            last = pressed;
        }
    }
    delay(5);
}
