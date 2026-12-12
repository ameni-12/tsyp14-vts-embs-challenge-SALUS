#ifndef STUB_WIRE_H
#define STUB_WIRE_H
#include <stddef.h>
#include <stdint.h>
class TwoWire {
public:
    bool begin(int sdaPin, int sclPin, uint32_t frequency);
    void beginTransmission(uint16_t address);
    void beginTransmission(uint8_t address);
    void beginTransmission(int address);
    size_t write(uint8_t data);
    uint8_t endTransmission(bool sendStop);
    uint8_t requestFrom(uint16_t address, uint8_t size, bool sendStop);
    uint8_t requestFrom(uint16_t address, uint8_t size, uint8_t sendStop);
    uint8_t requestFrom(int address, int size, int sendStop);
    int read();
};
extern TwoWire Wire;
#endif
