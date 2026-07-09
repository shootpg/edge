#include <errno.h>
#include <fcntl.h>
#include <linux/gpio.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

#define DEFAULT_CHIP "/dev/gpiochip0"
#define DEFAULT_DS18B20_GPIO 88
#define DEFAULT_RELAY_GPIO 89
#define DEFAULT_LED_GPIO 83

static int chip_fd = -1;
static int ds_fd = -1;
static struct gpiohandle_data ds_data;
static unsigned char last_scratchpad[9];
static int last_raw_temp = 0;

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

static int open_chip(void) {
    chip_fd = open(DEFAULT_CHIP, O_RDWR);
    return chip_fd >= 0 ? 0 : -1;
}

static int init_ds(int gpio) {
    struct gpiohandle_request req;
    memset(&req, 0, sizeof(req));
    req.lineoffsets[0] = (unsigned int)gpio;
    req.flags = GPIOHANDLE_REQUEST_OUTPUT;
    req.default_values[0] = 1;
    req.lines = 1;
    snprintf(req.consumer_label, sizeof(req.consumer_label), "edge-ds18b20");
    if (ioctl(chip_fd, GPIO_GET_LINEHANDLE_IOCTL, &req) < 0)
        return -1;
    ds_fd = req.fd;
    ds_data.values[0] = 1;
    return 0;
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

static int read_temp_milli_c(void) {
    memset(last_scratchpad, 0, sizeof(last_scratchpad));
    last_raw_temp = 0;
    if (!ow_reset())
        return -1000000;
    ow_write_byte(0xCC);
    ow_write_byte(0x44);
    udelay(850000);
    if (!ow_reset())
        return -1000001;
    ow_write_byte(0xCC);
    ow_write_byte(0xBE);
    for (int i = 0; i < 9; i++)
        last_scratchpad[i] = ow_read_byte();
    if (crc8(last_scratchpad, 8) != last_scratchpad[8])
        return -1000002;
    short raw = (short)((last_scratchpad[1] << 8) | last_scratchpad[0]);
    last_raw_temp = raw;
    return raw * 625 / 10;
}

static int set_gpio_value(int gpio, int value, const char *label) {
    struct gpiohandle_request req;
    struct gpiohandle_data data;
    memset(&req, 0, sizeof(req));
    memset(&data, 0, sizeof(data));
    req.lineoffsets[0] = (unsigned int)gpio;
    req.flags = GPIOHANDLE_REQUEST_OUTPUT;
    req.default_values[0] = value ? 1 : 0;
    req.lines = 1;
    snprintf(req.consumer_label, sizeof(req.consumer_label), "%s", label);
    if (ioctl(chip_fd, GPIO_GET_LINEHANDLE_IOCTL, &req) < 0)
        return -1;
    data.values[0] = value ? 1 : 0;
    int rc = ioctl(req.fd, GPIOHANDLE_SET_LINE_VALUES_IOCTL, &data);
    close(req.fd);
    return rc;
}

static int arg_int(int argc, char **argv, const char *name, int def) {
    for (int i = 1; i + 1 < argc; i++) {
        if (strcmp(argv[i], name) == 0)
            return atoi(argv[i + 1]);
    }
    return def;
}

static void usage(const char *argv0) {
    fprintf(stderr,
            "usage: %s read-temp [--ds-gpio N]\n"
            "       %s set-relay --value 0|1 [--relay-gpio N]\n"
            "       %s set-led --value 0|1 [--led-gpio N]\n",
            argv0, argv0, argv0);
}

int main(int argc, char **argv) {
    if (argc < 2) {
        usage(argv[0]);
        return 2;
    }
    const char *cmd = argv[1];
    if (open_chip() < 0) {
        printf("{\"ok\":false,\"error\":\"open %s failed: %s\"}\n", DEFAULT_CHIP, strerror(errno));
        return 1;
    }

    if (strcmp(cmd, "read-temp") == 0) {
        int gpio = arg_int(argc, argv, "--ds-gpio", DEFAULT_DS18B20_GPIO);
        int retries = arg_int(argc, argv, "--retries", 3);
        if (retries < 1)
            retries = 1;
        if (retries > 10)
            retries = 10;
        if (init_ds(gpio) < 0) {
            printf("{\"ok\":false,\"error\":\"DS18B20 GPIO init failed: %s\",\"ds18b20_gpio\":%d}\n", strerror(errno), gpio);
            close(chip_fd);
            return 1;
        }
        int temp = -1000000;
        int attempts = 0;
        for (int i = 0; i < retries; i++) {
            attempts = i + 1;
            temp = read_temp_milli_c();
            if (temp > -1000000)
                break;
            udelay(50000);
        }
        close(ds_fd);
        close(chip_fd);
        if (temp <= -1000000) {
            printf("{\"ok\":false,\"error\":\"DS18B20 read failed\",\"ds18b20_gpio\":%d,\"code\":%d,\"attempts\":%d,\"scratchpad\":\"", gpio, temp, attempts);
            for (int i = 0; i < 9; i++)
                printf("%02x", last_scratchpad[i]);
            printf("\"}\n");
            return 1;
        }
        printf("{\"ok\":true,\"temp_milli_c\":%d,\"temp_c\":%.3f,\"raw\":%d,\"attempts\":%d,\"scratchpad\":\"", temp, temp / 1000.0, last_raw_temp, attempts);
        for (int i = 0; i < 9; i++)
            printf("%02x", last_scratchpad[i]);
        printf("\",\"ds18b20_gpio\":%d}\n", gpio);
        return 0;
    }

    if (strcmp(cmd, "set-relay") == 0 || strcmp(cmd, "set-led") == 0) {
        int value = arg_int(argc, argv, "--value", -1);
        if (value != 0 && value != 1) {
            printf("{\"ok\":false,\"error\":\"--value must be 0 or 1\"}\n");
            close(chip_fd);
            return 2;
        }
        int gpio = strcmp(cmd, "set-relay") == 0
            ? arg_int(argc, argv, "--relay-gpio", DEFAULT_RELAY_GPIO)
            : arg_int(argc, argv, "--led-gpio", DEFAULT_LED_GPIO);
        const char *label = strcmp(cmd, "set-relay") == 0 ? "edge-relay" : "edge-led";
        int rc = set_gpio_value(gpio, value, label);
        int saved_errno = errno;
        close(chip_fd);
        if (rc < 0) {
            printf("{\"ok\":false,\"error\":\"GPIO set failed: %s\",\"gpio\":%d,\"value\":%d}\n", strerror(saved_errno), gpio, value);
            return 1;
        }
        printf("{\"ok\":true,\"gpio\":%d,\"value\":%d,\"output\":\"%s\"}\n", gpio, value, strcmp(cmd, "set-relay") == 0 ? "relay" : "led");
        return 0;
    }

    close(chip_fd);
    usage(argv[0]);
    return 2;
}
