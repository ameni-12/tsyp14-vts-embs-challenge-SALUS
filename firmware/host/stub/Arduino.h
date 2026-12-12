// Declarations of the Arduino-ESP32 calls the two sketches use, with the signatures in the
// Arduino-ESP32 documentation. They let the host compiler check the sketches for syntax and
// types (`make sketch-check`) where no ESP32 toolchain is installed. They declare; nothing
// here is ever linked or run.
#ifndef STUB_ARDUINO_H
#define STUB_ARDUINO_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define HIGH 1
#define LOW 0
#define INPUT_PULLUP 0x05
#define OUTPUT 0x03

void pinMode(uint8_t pin, uint8_t mode);
void digitalWrite(uint8_t pin, uint8_t value);
int digitalRead(uint8_t pin);
void delay(uint32_t ms);

class HardwareSerial {
public:
    void begin(unsigned long baud);
    size_t setRxBufferSize(size_t size);
    int available();
    size_t readBytes(uint8_t *buffer, size_t length);
    size_t write(const uint8_t *buffer, size_t size);
};
extern HardwareSerial Serial;

void setup();
void loop();

#endif
