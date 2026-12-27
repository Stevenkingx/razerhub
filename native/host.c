/* SPDX-License-Identifier: GPL-2.0-or-later
 * Runs OpenRazer's driver in an ordinary program: one handle per HID interface, whose files
 * (dpi, matrix_effect_wave...) are called instead of being shown under /sys. */
#include "shim.h"
#include <fcntl.h>
#include <stdarg.h>
#include <sys/ioctl.h>
#include <sys/random.h>
#include <time.h>
#include <unistd.h>
#define FEATURE_SET(n) _IOC(_IOC_WRITE | _IOC_READ, 'H', 0x06, n)
#define FEATURE_GET(n) _IOC(_IOC_WRITE | _IOC_READ, 'H', 0x07, n)
#define OUTPUT_SET(n) _IOC(_IOC_WRITE | _IOC_READ, 'H', 0x0B, n)

extern struct hid_driver *shim_razer_mouse_driver, *shim_razer_kbd_driver, *shim_razer_accessory_driver, *shim_razer_kraken_driver;
static struct hid_driver **drivers[] = {&shim_razer_mouse_driver, &shim_razer_kbd_driver, &shim_razer_accessory_driver, &shim_razer_kraken_driver};

struct handle { struct hid_device hid; struct usb_interface intf; struct usb_host_interface alt; struct usb_device usb; struct usb_config config; struct hid_driver *driver; };

void shim_log(const char *format, ...) {
    if (!getenv("RAZERHUB_DRIVER_LOG")) return;
    va_list a; va_start(a, format); vfprintf(stderr, format, a); va_end(a); fputc('\n', stderr);
}
void shim_sleep_us(unsigned long us) { struct timespec t = {us / 1000000, us % 1000000 * 1000}; nanosleep(&t, NULL); }
void get_random_bytes(void *p, size_t n) { if (getrandom(p, n, 0) < 0) memset(p, 0, n); }
int kstrtouint(const char *s, unsigned int base, unsigned int *out) {
    char *end; errno = 0; unsigned long v = strtoul(s, &end, base);
    if (end == s || errno || v > 0xffffffffUL || (*end && *end != '\n')) return -EINVAL;
    *out = v; return 0;
}
int kstrtobool(const char *s, bool *out) {
    if (strchr("1yYtT", s[0]) && s[0]) { *out = true; return 0; }
    if (strchr("0nNfF", s[0]) && s[0]) { *out = false; return 0; }
    return -EINVAL;
}
const char *dmi_get_system_info(int field) {
    static char value[4][128]; static const char *names[] = {"", "sys_vendor", "product_name", "product_serial"};
    char path[64]; snprintf(path, sizeof path, "/sys/class/dmi/id/%s", names[field]);
    FILE *f = fopen(path, "r"); value[field][0] = 0;
    if (f) { if (fgets(value[field], 128, f)) value[field][strcspn(value[field], "\n")] = 0; fclose(f); }
    return value[field];
}
int device_create_file(struct device *dev, const struct device_attribute *attr) {
    for (int i = 0; i < dev->count; i++) if (dev->files[i] == attr) return -EEXIST;
    if (dev->count == 256) return -ENOMEM;
    dev->files[dev->count++] = attr; return 0;
}
void device_remove_file(struct device *dev, const struct device_attribute *attr) { (void)dev; (void)attr; }
struct usb_interface *usb_ifnum_to_if(struct usb_device *dev, unsigned int n) { (void)dev; (void)n; return NULL; }

/* A HID class request on the control endpoint. hidraw sends the same transfer: the first byte it is
 * given is the report number, and is left out of the transfer when that number is 0. */
int usb_control_msg(struct usb_device *dev, unsigned int pipe, u8 request, u8 type, u16 value, u16 index, void *data, u16 size, int timeout) {
    (void)pipe; (void)type; (void)timeout;
    u8 kind = value >> 8, number = value & 0xff, buf[1025] = {0};
    int fd = index < 32 ? dev->nodes[index] : -1, unnumbered = number == 0, n;
    if (dev->quiet) return size;
    if (fd < 0) return -ENODEV;
    if (size > 1024) return -EINVAL;
    if (request == HID_REQ_SET_REPORT) {
        memcpy(buf + unnumbered, data, size);
        if (!unnumbered && buf[0] != number) return -EINVAL;
        if (kind == 3) n = ioctl(fd, FEATURE_SET(size + unnumbered), buf);
        else if (kind == 2) n = ioctl(fd, OUTPUT_SET(size + unnumbered), buf);
        else return -EOPNOTSUPP;
        return n < 0 ? -errno : size;
    }
    if (request != HID_REQ_GET_REPORT || kind != 3) return -EOPNOTSUPP;
    buf[0] = number;
    n = ioctl(fd, FEATURE_GET(size + unnumbered), buf);
    if (n < 0) return -errno;
    n -= unnumbered; if (n > size) n = size;
    if (n > 0) memcpy(data, buf + unnumbered, n);
    return n;
}

/* nodes: an open /dev/hidraw descriptor for each interface number, -1 where there is none. */
struct handle *rz_open(int vendor, int product, int number, int subclass, int protocol, const int *nodes, int count, const char *name) {
    struct handle *h = calloc(1, sizeof *h);
    if (!h) return NULL;
    h->usb.descriptor.idVendor = vendor; h->usb.descriptor.idProduct = product;
    h->config.desc.bNumInterfaces = count; h->usb.actconfig = &h->config;
    for (int i = 0; i < 32; i++) h->usb.nodes[i] = i < count ? nodes[i] : -1;
    h->alt.desc.bInterfaceNumber = number; h->alt.desc.bInterfaceClass = 3;
    h->alt.desc.bInterfaceSubClass = subclass; h->alt.desc.bInterfaceProtocol = protocol;
    h->intf.cur_altsetting = &h->alt; h->intf.usb = &h->usb;
    h->hid.dev.parent = &h->intf.dev; h->hid.vendor = vendor; h->hid.product = product;
    snprintf(h->hid.name, sizeof h->hid.name, "%s", name);
    for (size_t d = 0; d < ARRAY_SIZE(drivers); d++)
        for (const struct hid_device_id *id = (*drivers[d])->id_table; id->vendor; id++)
            if (id->vendor == (u32)vendor && id->product == (u32)product) {
                h->driver = *drivers[d];
                /* A keyboard is put in its normal mode when the module finds it, which resets its polling rate. This
                 * is opened much more often, so nothing is sent; native.py takes care of the mode. Accessories stay as
                 * they are: some only work after what the driver sends. */
                h->usb.quiet = h->driver == shim_razer_kbd_driver || h->driver == shim_razer_mouse_driver;
                if ((h->driver->match && !h->driver->match(&h->hid, false)) || h->driver->probe(&h->hid, id)) { free(h); return NULL; }
                h->usb.quiet = false;
                return h;
            }
    free(h); return NULL;
}
int rz_supported(int vendor, int product) {
    for (size_t d = 0; d < ARRAY_SIZE(drivers); d++)
        for (const struct hid_device_id *id = (*drivers[d])->id_table; id->vendor; id++)
            if (id->vendor == (u32)vendor && id->product == (u32)product) return 1;
    return 0;
}
int rz_total(void) { int n = 0; for (size_t d = 0; d < ARRAY_SIZE(drivers); d++) for (const struct hid_device_id *id = (*drivers[d])->id_table; id->vendor; id++) n++; return n; }
void rz_close(struct handle *h) { if (h->driver->remove) h->driver->remove(&h->hid); free(h); }
const char *rz_driver(struct handle *h) { return h->driver->name; }
int rz_count(struct handle *h) { return h->hid.dev.count; }
const char *rz_name(struct handle *h, int i) { return h->hid.dev.files[i]->attr.name; }
int rz_mode(struct handle *h, int i) { return h->hid.dev.files[i]->attr.mode; }
/* buf: at least a page. Both return the byte count or a negative errno, as the kernel's do. */
int rz_show(struct handle *h, int i, char *buf) {
    const struct device_attribute *a = h->hid.dev.files[i];
    return a->show ? a->show(&h->hid.dev, (struct device_attribute *)a, buf) : -EACCES;
}
int rz_store(struct handle *h, int i, const char *buf, int n) {
    const struct device_attribute *a = h->hid.dev.files[i];
    return a->store ? a->store(&h->hid.dev, (struct device_attribute *)a, buf, n) : -EACCES;
}
