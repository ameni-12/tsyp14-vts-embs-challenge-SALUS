/* The pulse sensor board without the board: the same sal_sensor_app.c the ESP32 runs, with a
 * register-level model of the MAX30102 behind its I2C hooks.
 *
 *     sensor_sim SERIAL_PORT [STORAGE_FILE]
 *
 * The model fills its FIFO at 25 samples a second with a 72 beats/min pulse on a steady
 * level, as a fingertip gives. SIGUSR1 switches the pulse off and on. SIGUSR2 holds BOOT 3 s.
 */
#include "sal_sensor_app.h"
#include "sim_port.h"

#define FIFO_DEPTH 32

static struct {
    uint8_t reg[256];
    uint32_t fifo[FIFO_DEPTH][2];
    unsigned wr, rd, count, byte_at;
    int64_t started_ms;
    uint64_t produced;
    bool pulse, running;
} chip = {.pulse = true};
static int64_t boot_until;

/* One beat every 833 ms as a triangle: a dip of about 1.5 % of the level at each heartbeat. */
static uint32_t level(uint32_t steady, uint64_t index)
{
    const uint64_t phase = (index * 40) % 833;
    const uint64_t dip = phase < 250 ? phase : (phase < 500 ? 500 - phase : 0);
    return chip.pulse ? steady - (uint32_t)(steady * dip / 16000) : steady;
}

static void chip_advance(void)
{
    if (!chip.running) {
        return;
    }
    const uint64_t due = (uint64_t)(sim_now_ms(NULL) - chip.started_ms) / 40;
    while (chip.produced < due) {
        if (chip.count == FIFO_DEPTH) { /* rollover: the oldest sample is overwritten */
            chip.rd = (chip.rd + 1) % FIFO_DEPTH;
            chip.count--;
            if (chip.reg[0x05] < 31) {
                chip.reg[0x05]++;
            }
        }
        chip.fifo[chip.wr][0] = level(90000, chip.produced);
        chip.fifo[chip.wr][1] = level(110000, chip.produced);
        chip.wr = (chip.wr + 1) % FIFO_DEPTH;
        chip.count++;
        chip.produced++;
    }
}

static bool i2c_write(void *ctx, uint8_t reg, uint8_t value)
{
    (void)ctx;
    chip_advance();
    if (reg == 0x09 && (value & 0x40)) { /* reset */
        memset(chip.reg, 0, sizeof chip.reg);
        chip.wr = chip.rd = chip.count = chip.byte_at = 0;
        chip.running = false;
        return true;
    }
    chip.reg[reg] = value;
    if (reg == 0x09 && (value & 0x07) == 0x03 && !chip.running) {
        chip.running = true;
        chip.started_ms = sim_now_ms(NULL);
        chip.produced = 0;
    }
    if (reg == 0x04 || reg == 0x06) {
        chip.wr = chip.rd = chip.count = chip.byte_at = 0;
    }
    return true;
}

static bool i2c_read(void *ctx, uint8_t reg, uint8_t *data, size_t len)
{
    (void)ctx;
    chip_advance();
    for (size_t i = 0; i < len; i++) {
        if (reg == 0xFF) {
            data[i] = 0x15;
        } else if (reg == 0x04) {
            data[i] = (uint8_t)chip.wr;
        } else if (reg == 0x06) {
            data[i] = (uint8_t)chip.rd;
        } else if (reg == 0x07) {
            const uint32_t value = chip.count ? chip.fifo[chip.rd][chip.byte_at / 3] : 0;
            data[i] = (uint8_t)(value >> (16 - 8 * (chip.byte_at % 3)));
            if (++chip.byte_at == 6) {
                chip.byte_at = 0;
                if (chip.count) {
                    chip.rd = (chip.rd + 1) % FIFO_DEPTH;
                    chip.count--;
                }
            }
        } else {
            data[i] = chip.reg[reg];
        }
    }
    return true;
}

static bool boot_pressed(void *ctx)
{
    return sim_now_ms(ctx) < boot_until;
}

static void set_led(void *ctx, bool on)
{
    (void)ctx;
    (void)on;
}

int main(int argc, char **argv)
{
    static sal_sensor_app_t app;
    const sal_sensor_hal_t hal = {NULL, sim_now_ms, sim_write, sim_nv_load, sim_nv_store,
                                  i2c_write, i2c_read, boot_pressed, set_led};
    uint8_t buf[256];
    sim_open(argc, argv);
    sal_sensor_app_init(&app, &hal);
    for (;;) {
        const int n = sim_read(buf, sizeof buf);
        if (n < 0) {
            return 0;
        }
        if (sim_signal_1) {
            sim_signal_1 = 0;
            chip.pulse = !chip.pulse;
        }
        if (sim_signal_2) {
            sim_signal_2 = 0;
            boot_until = sim_now_ms(NULL) + 3000;
        }
        if (n > 0) {
            sal_sensor_app_rx(&app, buf, (size_t)n);
        }
        sal_sensor_app_poll(&app);
    }
}
