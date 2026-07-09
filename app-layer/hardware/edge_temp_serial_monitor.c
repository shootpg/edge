#include <errno.h>
#include <fcntl.h>
#include <linux/gpio.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

#define DEFAULT_CHIP "/dev/gpiochip0"
#define DEFAULT_DS18B20_GPIO 88

static volatile sig_atomic_t keep_running = 1;
static int chip_fd = -1;
static int ds_fd = -1;
static struct gpiohandle_data ds_data;

static void on_signal(int sig) {
    (void)sig;
    keep_running = 0;
}

static void udelay(int us) {
    struct timespec now, end;
    clock_gettime(CLOCK_MONOTONIC, &now);
    end = now;
    end.tv_nsec += us * 1000L;
    while (end.tv_nsec >= 1000000000L) {
        end.tv_sec += 1;
        end.tv_nsec -= 1000000000L;
    }
    do {
        clock_gettime(CLOCK_MONOTONIC, &now);
    } while (now.tv_sec < end.tv_sec || (now.tv_sec == end.tv_sec && now.tv_nsec < end.tv_nsec));
}

static int init_ds(int gpio) {
    chip_fd = open(DEFAULT_CHIP, O_RDWR);
    if (chip_fd < 0)
        return -1;

    struct gpiohandle_request req;
    memset(&req, 0, sizeof(req));
    req.lineoffsets[0] = (unsigned int)gpio;
    req.flags = GPIOHANDLE_REQUEST_OUTPUT;
    req.default_values[0] = 1;
    req.lines = 1;
    snprintf(req.consumer_label, sizeof(req.consumer_label), "edge-temp-serial");
    if (ioctl(chip_fd, GPIO_GET_LINEHANDLE_IOCTL, &req) < 0)
        return -1;
    ds_fd = req.fd;
    ds_data.values[0] = 1;
    return 0;
}

static void cleanup(void) {
    if (ds_fd >= 0)
        close(ds_fd);
    if (chip_fd >= 0)
        close(chip_fd);
}

static void ds_low(void) {
    ds_data.values[0] = 0;
    ioctl(ds_fd, GPIOHANDLE_SET_LINE_VALUES_IOCTL, &ds_data);
}

static void ds_high(void) {
    ds_data.values[0] = 1;
    ioctl(ds_fd, GPIOHANDLE_SET_LINE_VALUES_IOCTL, &ds_data);
}

static int ds_read(void) {
    struct gpiohandle_data data;
    memset(&data, 0, sizeof(data));
    if (ioctl(ds_fd, GPIOHANDLE_GET_LINE_VALUES_IOCTL, &data) < 0)
        return 1;
    return data.values[0] ? 1 : 0;
}

static int ow_reset(void) {
    ds_low();
    udelay(500);
    ds_high();
    udelay(70);
    int present = !ds_read();
    udelay(410);
    return present;
}

static void ow_write_bit(int bit) {
    ds_low();
    if (bit) {
        udelay(2);
        ds_high();
        udelay(65);
    } else {
        udelay(65);
        ds_high();
        udelay(2);
    }
}

static int ow_read_bit(void) {
    ds_low();
    udelay(2);
    ds_high();
    udelay(8);
    int bit = ds_read();
    udelay(60);
    return bit;
}

static void ow_write_byte(unsigned char byte) {
    for (int i = 0; i < 8; i++) {
        ow_write_bit(byte & 1);
        byte >>= 1;
    }
}

static unsigned char ow_read_byte(void) {
    unsigned char byte = 0;
    for (int i = 0; i < 8; i++) {
        byte >>= 1;
        if (ow_read_bit())
            byte |= 0x80;
    }
    return byte;
}

static unsigned char crc8(const unsigned char *data, int len) {
    unsigned char crc = 0;
    for (int i = 0; i < len; i++) {
        crc ^= data[i];
        for (int j = 0; j < 8; j++) {
            if (crc & 1)
                crc = (crc >> 1) ^ 0x8C;
            else
                crc >>= 1;
        }
    }
    return crc;
}

static int read_scratchpad(unsigned char data[9]) {
    memset(data, 0, 9);
    if (!ow_reset())
        return -1;
    ow_write_byte(0xCC);
    ow_write_byte(0x44);
    udelay(850000);
    if (!ow_reset())
        return -2;
    ow_write_byte(0xCC);
    ow_write_byte(0xBE);
    for (int i = 0; i < 9; i++)
        data[i] = ow_read_byte();
    return 0;
}

static int arg_int(int argc, char **argv, const char *name, int def) {
    for (int i = 1; i + 1 < argc; i++) {
        if (strcmp(argv[i], name) == 0)
            return atoi(argv[i + 1]);
    }
    return def;
}

static void print_time_prefix(void) {
    time_t now = time(NULL);
    struct tm tmv;
    localtime_r(&now, &tmv);
    printf("%04d-%02d-%02d %02d:%02d:%02d ",
           tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday,
           tmv.tm_hour, tmv.tm_min, tmv.tm_sec);
}

static void usage(const char *argv0) {
    fprintf(stderr, "usage: %s [--gpio 88] [--interval-ms 1000] [--samples 0] [--retries 3]\n", argv0);
}

int main(int argc, char **argv) {
    int gpio = arg_int(argc, argv, "--gpio", DEFAULT_DS18B20_GPIO);
    int interval_ms = arg_int(argc, argv, "--interval-ms", 1000);
    int samples = arg_int(argc, argv, "--samples", 0);
    int retries = arg_int(argc, argv, "--retries", 3);
    if (interval_ms < 900)
        interval_ms = 900;
    if (retries < 1)
        retries = 1;
    if (retries > 10)
        retries = 10;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
            usage(argv[0]);
            return 0;
        }
    }

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    setvbuf(stdout, NULL, _IOLBF, 0);

    if (init_ds(gpio) < 0) {
        fprintf(stderr, "init GPIO%d on %s failed: %s\n", gpio, DEFAULT_CHIP, strerror(errno));
        cleanup();
        return 1;
    }

    printf("edge-temp-serial-monitor gpio=%d interval_ms=%d samples=%d retries=%d\n", gpio, interval_ms, samples, retries);
    printf("Columns: time sample status attempts temp_c raw crc scratchpad note\n");

    int sample = 0;
    while (keep_running && (samples <= 0 || sample < samples)) {
        unsigned char data[9] = {0};
        int rc = -1;
        unsigned char crc = 0;
        short raw = 0;
        double temp_c = 0.0;
        int attempts = 0;
        for (int i = 0; i < retries; i++) {
            attempts = i + 1;
            rc = read_scratchpad(data);
            crc = crc8(data, 8);
            if (rc == 0 && crc == data[8]) {
                raw = (short)((data[1] << 8) | data[0]);
                temp_c = raw * 0.0625;
                break;
            }
            udelay(50000);
        }

        print_time_prefix();
        printf("sample=%d ", ++sample);
        if (rc != 0 || crc != data[8]) {
            printf("BAD attempts=%d temp_c=- raw=- crc=", attempts);
            if (rc == 0)
                printf("%02x/%02x", crc, data[8]);
            else
                printf("-");
            printf(" scratchpad=");
        } else {
            printf("OK  attempts=%d temp_c=%.4f raw=%d crc=%02x/%02x scratchpad=",
                   attempts, temp_c, raw, crc, data[8]);
        }
        for (int i = 0; i < 9; i++)
            printf("%02x", data[i]);
        if (rc == -1)
            printf(" note=no_presence_on_convert_reset");
        else if (rc == -2)
            printf(" note=no_presence_on_read_reset");
        else if (crc != data[8])
            printf(" note=crc_mismatch_ignore_this_sample");
        printf("\n");

        usleep((useconds_t)interval_ms * 1000U);
    }

    cleanup();
    return 0;
}
