/* The ECU board without the board: the same sal_ecu_app.c the ESP32 runs, on a serial port.
 *
 *     ecu_sim SERIAL_PORT [STORAGE_FILE]
 *
 * SIGUSR1 presses the cancel button for 300 ms. SIGUSR2 holds BOOT for 3 s.
 * With SALUS_SIM_VERBOSE set it prints the two LEDs whenever they change.
 */
#include "sal_ecu_app.h"
#include "sim_port.h"

static sal_aes128_t aes;
static int64_t cancel_until, boot_until;
static int led_status = -1, led_brake = -1;

static uint32_t random32(void *ctx)
{
    uint32_t value = 0;
    FILE *file = fopen("/dev/urandom", "rb");
    (void)ctx;
    if (file == NULL || fread(&value, sizeof value, 1, file) != 1) {
        abort(); /* never run the ECU on predictable nonces */
    }
    fclose(file);
    return value;
}

static void aes_set_key(void *ctx, const uint8_t key[16])
{
    (void)ctx;
    sal_aes128_set_key(&aes, key);
}

static void aes_encrypt(void *ctx, const uint8_t in[16], uint8_t out[16])
{
    (void)ctx;
    sal_aes128_encrypt(&aes, in, out);
}

static bool cancel_pressed(void *ctx)
{
    return sim_now_ms(ctx) < cancel_until;
}

static bool boot_pressed(void *ctx)
{
    return sim_now_ms(ctx) < boot_until;
}

static void set_leds(void *ctx, bool status, bool brake)
{
    (void)ctx;
    if ((status != led_status || brake != led_brake) && getenv("SALUS_SIM_VERBOSE") != NULL) {
        printf("leds status=%d brake=%d\n", status, brake);
        fflush(stdout);
    }
    led_status = status;
    led_brake = brake;
}

int main(int argc, char **argv)
{
    static sal_ecu_app_t app;
    const sal_ecu_hal_t hal = {NULL, sim_now_ms, random32, sim_write, sim_nv_load, sim_nv_store,
                               aes_set_key, aes_encrypt, cancel_pressed, boot_pressed, set_leds};
    uint8_t buf[256];
    sim_open(argc, argv);
    sal_ecu_app_init(&app, &hal);
    for (;;) {
        const int n = sim_read(buf, sizeof buf);
        if (n < 0) {
            return 0;
        }
        if (sim_signal_1) {
            sim_signal_1 = 0;
            cancel_until = sim_now_ms(NULL) + 300;
        }
        if (sim_signal_2) {
            sim_signal_2 = 0;
            boot_until = sim_now_ms(NULL) + 3000;
        }
        if (n > 0) {
            sal_ecu_app_rx(&app, buf, (size_t)n);
        }
        sal_ecu_app_poll(&app);
    }
}
