/* Shared by the two host simulators: a serial port (a pseudo-terminal in the tests), a
 * millisecond clock, a file standing in for the board's flash, and signals standing in for
 * the buttons. Header-only so each simulator stays one translation unit. */
#ifndef SIM_PORT_H
#define SIM_PORT_H

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

static int sim_fd = -1;
static const char *sim_nv_path;
static uint8_t sim_nv_ram[64];
static size_t sim_nv_ram_len;
static volatile sig_atomic_t sim_signal_1, sim_signal_2, sim_quit;

static int64_t sim_now_ms(void *ctx)
{
    struct timespec ts;
    (void)ctx;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void sim_write(void *ctx, const uint8_t *data, size_t len)
{
    (void)ctx;
    while (len > 0) {
        const ssize_t n = write(sim_fd, data, len);
        if (n < 0 && errno != EINTR && errno != EAGAIN) {
            return; /* the other end is gone; the main loop notices */
        }
        if (n > 0) {
            data += n;
            len -= (size_t)n;
        }
    }
}

static bool sim_nv_load(void *ctx, uint8_t *record, size_t len)
{
    (void)ctx;
    if (sim_nv_path == NULL) {
        if (sim_nv_ram_len != len) {
            return false;
        }
        memcpy(record, sim_nv_ram, len);
        return true;
    }
    FILE *file = fopen(sim_nv_path, "rb");
    if (file == NULL) {
        return false;
    }
    const size_t got = fread(record, 1, len, file);
    fclose(file);
    return got == len;
}

static bool sim_nv_store(void *ctx, const uint8_t *record, size_t len)
{
    (void)ctx;
    if (sim_nv_path == NULL) {
        if (len > sizeof sim_nv_ram) {
            return false;
        }
        memcpy(sim_nv_ram, record, len);
        sim_nv_ram_len = len;
        return true;
    }
    const int fd = open(sim_nv_path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (fd < 0) {
        return false;
    }
    const ssize_t put = write(fd, record, len);
    close(fd);
    return put == (ssize_t)len;
}

static void sim_on_signal(int number)
{
    if (number == SIGUSR1) {
        sim_signal_1 = 1;
    } else if (number == SIGUSR2) {
        sim_signal_2 = 1;
    } else {
        sim_quit = 1;
    }
}

/* Open the port named on the command line in raw mode and install the signal handlers. */
static void sim_open(int argc, char **argv)
{
    struct termios tio;
    struct sigaction action;
    if (argc < 2 || argc > 3) {
        fprintf(stderr, "usage: %s SERIAL_PORT [STORAGE_FILE]\n", argv[0]);
        exit(2);
    }
    sim_nv_path = argc == 3 ? argv[2] : NULL;
    sim_fd = open(argv[1], O_RDWR | O_NOCTTY);
    if (sim_fd < 0 || tcgetattr(sim_fd, &tio) != 0) {
        perror(argv[1]);
        exit(2);
    }
    cfmakeraw(&tio);
    tcsetattr(sim_fd, TCSANOW, &tio);
    memset(&action, 0, sizeof action);
    action.sa_handler = sim_on_signal;
    sigaction(SIGUSR1, &action, NULL);
    sigaction(SIGUSR2, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    sigaction(SIGINT, &action, NULL);
}

/* Wait up to a millisecond for bytes. Returns how many were read, or -1 when the port closed. */
static int sim_read(uint8_t *buf, size_t max)
{
    struct pollfd pfd = {sim_fd, POLLIN, 0};
    if (sim_quit) {
        return -1;
    }
    if (poll(&pfd, 1, 1) <= 0) {
        return 0;
    }
    if (pfd.revents & POLLIN) {
        const ssize_t n = read(sim_fd, buf, max);
        if (n > 0) {
            return (int)n;
        }
        return (n < 0 && (errno == EINTR || errno == EAGAIN)) ? 0 : -1;
    }
    return (pfd.revents & (POLLHUP | POLLERR)) ? -1 : 0;
}

#endif
