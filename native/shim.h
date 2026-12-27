/* SPDX-License-Identifier: GPL-2.0-or-later
 * The few kernel services OpenRazer's driver uses, provided by an ordinary program, so that its
 * source compiles unchanged as a library. Nothing is loaded into the kernel: the one function that
 * reaches the hardware, usb_control_msg(), goes through /dev/hidraw*. */
#ifndef SHIM_H
#define SHIM_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <pthread.h>
#include <sys/types.h>
#include <asm/byteorder.h>
#include "/usr/include/linux/input-event-codes.h"
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64; typedef int32_t s32;
typedef unsigned int uint_; typedef int64_t ktime_t; typedef uint16_t __le16_;
#define __init
#define __exit
#define GFP_KERNEL 0
#define GFP_ATOMIC 0
#define KERN_WARNING "warning: "
#define KERN_ERR "error: "
#define KERN_INFO "info: "
#define KERN_ALERT "alert: "
#define KERN_CRIT "critical: "
#define KERN_DEBUG "debug: "
void shim_log(const char *format, ...) __attribute__((format(printf, 1, 2)));
#define printk(...) shim_log(__VA_ARGS__)
#define pr_err(...) shim_log(__VA_ARGS__)
#define dev_err(dev, ...) shim_log(__VA_ARGS__)
#define dev_info(dev, ...) shim_log(__VA_ARGS__)
#define dev_warn(dev, ...) shim_log(__VA_ARGS__)
#define hid_err(dev, ...) shim_log(__VA_ARGS__)
#define WARN_ON(x) (!!(x))
#define WARN_ONCE(x, ...) ({ int bad_ = !!(x); if (bad_) shim_log(__VA_ARGS__); bad_; })
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define BIT(n) (1UL << (n))
#define min(a, b) ((a) < (b) ? (a) : (b))
#define max(a, b) ((a) > (b) ? (a) : (b))
#define min_t(t, a, b) ((t)(a) < (t)(b) ? (t)(a) : (t)(b))
#define clamp(v, lo, hi) min(max(v, lo), hi)
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define cpu_to_be16 __cpu_to_be16
#define be16_to_cpu __be16_to_cpu
#define cpu_to_le16 __cpu_to_le16
#define le16_to_cpu __le16_to_cpu
#define PAGE_SIZE 4096
#define scnprintf snprintf
#define kzalloc(n, f) calloc(1, n)
#define kmalloc(n, f) malloc(n)
#define kfree free
static inline void *kmemdup(const void *p, size_t n, int f) { void *q = malloc(n); (void)f; return q ? memcpy(q, p, n) : q; }
#define simple_strtoul strtoul
static inline ssize_t strscpy(char *to, const char *from, size_t n) { snprintf(to, n, "%s", from ? from : ""); return strlen(to); }
#define BITS_PER_BYTE 8
#define BITS_PER_LONG (8 * sizeof(long))
#define DECLARE_BITMAP(name, bits) unsigned long name[((bits) + BITS_PER_LONG - 1) / BITS_PER_LONG]
#define bitmap_set(p, at, n) ((void)(p))
int kstrtouint(const char *s, unsigned int base, unsigned int *out);
int kstrtobool(const char *s, bool *out);
void shim_sleep_us(unsigned long us);
#define usleep_range(a, b) shim_sleep_us(a)
#define msleep(ms) shim_sleep_us((ms) * 1000UL)
#define mdelay msleep
void get_random_bytes(void *p, size_t n);

struct mutex { pthread_mutex_t m; };
#define mutex_init(x) pthread_mutex_init(&(x)->m, NULL)
#define mutex_lock(x) pthread_mutex_lock(&(x)->m)
#define mutex_unlock(x) pthread_mutex_unlock(&(x)->m)
#define mutex_is_locked(x) ({ int free_ = !pthread_mutex_trylock(&(x)->m); if (free_) pthread_mutex_unlock(&(x)->m); !free_; })

struct device;
struct attribute { const char *name; unsigned short mode; };
struct device_attribute {
    struct attribute attr;
    ssize_t (*show)(struct device *, struct device_attribute *, char *);
    ssize_t (*store)(struct device *, struct device_attribute *, const char *, size_t);
};
#define DEVICE_ATTR(n, m, s, t) struct device_attribute dev_attr_##n = {{#n, m}, s, t}
struct bus_type { int unused; };
struct device { struct device *parent; const struct bus_type *bus; void *data; const struct device_attribute *files[256]; int count; };
int device_create_file(struct device *dev, const struct device_attribute *attr);
void device_remove_file(struct device *dev, const struct device_attribute *attr);
#define dev_get_drvdata(d) ((d)->data)
#define dev_set_drvdata(d, p) ((d)->data = (p))

struct usb_config { struct { u8 bNumInterfaces; } desc; };
struct usb_device { struct { u16 idVendor, idProduct; } descriptor; struct usb_config *actconfig; int nodes[32]; bool quiet; };
#define device_find_child(d, data, match) ((struct device *)NULL)
#define put_device(d) ((void)(d))
struct usb_host_interface { struct { u8 bInterfaceNumber, bInterfaceClass, bInterfaceSubClass, bInterfaceProtocol; } desc; };
struct usb_interface { struct device dev; struct usb_host_interface *cur_altsetting; struct usb_device *usb; };
#define to_usb_interface(d) container_of(d, struct usb_interface, dev)
#define interface_to_usbdev(i) ((i)->usb)
#define usb_sndctrlpipe(d, e) 0
#define usb_rcvctrlpipe(d, e) 1
#define usb_disable_autosuspend(d) ((void)(d))
#define usb_enable_autosuspend(d) ((void)(d))
#define usb_get_dev(d) (d)
#define usb_put_dev(d) ((void)(d))
#define USB_CTRL_SET_TIMEOUT 5000
#define USB_TYPE_CLASS 0x20
#define USB_RECIP_INTERFACE 0x01
#define USB_DIR_OUT 0
#define USB_DIR_IN 0x80
#define USB_INTERFACE_PROTOCOL_KEYBOARD 1
#define USB_INTERFACE_PROTOCOL_MOUSE 2
#define HID_REQ_GET_REPORT 0x01
#define HID_REQ_SET_REPORT 0x09
int usb_control_msg(struct usb_device *dev, unsigned int pipe, u8 request, u8 type, u16 value, u16 index, void *data, u16 size, int timeout);
struct usb_interface *usb_ifnum_to_if(struct usb_device *dev, unsigned int n);

struct input_dev { unsigned long evbit[4], keybit[24], relbit[4]; int unused; };
#define input_report_key(d, c, v) ((void)(d))
#define input_report_rel(d, c, v) ((void)(d))
#define input_event(d, t, c, v) ((void)(d))
#define input_sync(d) ((void)(d))
#define input_set_capability(d, t, c) ((void)(d))
#define __set_bit(n, p) ((void)(p))
#define set_bit(n, p) ((void)(p))
#define test_bit(n, p) 0
#define clear_bit(n, p) ((void)(p))
struct hid_input { struct input_dev *input; };
struct hid_usage { unsigned hid; u16 code; u8 type; };
struct hid_field { struct hid_input *hidinput; unsigned application; };
struct hid_report { unsigned id; };
struct hid_device { struct device dev; u32 vendor, product; int type; char name[128]; };
struct hid_device_id { u16 bus, group; u32 vendor, product; unsigned long driver_data; };
struct hid_driver {
    const char *name; const struct hid_device_id *id_table;
    int (*probe)(struct hid_device *, const struct hid_device_id *);
    void (*remove)(struct hid_device *);
    bool (*match)(struct hid_device *, bool);
    int (*raw_event)(struct hid_device *, struct hid_report *, u8 *, int);
    int (*event)(struct hid_device *, struct hid_field *, struct hid_usage *, s32);
    int (*input_mapping)(struct hid_device *, struct hid_input *, struct hid_field *, struct hid_usage *, unsigned long **, int *);
    int (*input_configured)(struct hid_device *, struct hid_input *);
};
#define HID_USB_DEVICE(v, p) .bus = 3, .vendor = (v), .product = (p)
#define HID_CONNECT_DEFAULT 0
#define HID_INPUT_REPORT 0
#define HID_TYPE_USBMOUSE 1
#define HID_TYPE_USBNONE 2
#define HID_UP_GENDESK 0x00010000
#define HID_UP_KEYBOARD 0x00070000
#define HID_UP_BUTTON 0x00090000
#define HID_UP_CONSUMER 0x000c0000
#define HID_USAGE_PAGE 0xffff0000
#define HID_USAGE 0x0000ffff
#define HID_GD_KEYBOARD 0x00010006
#define HID_GD_MOUSE 0x00010002
#define HID_GD_WHEEL 0x00010038
#define hid_get_drvdata(h) ((h)->dev.data)
#define hid_set_drvdata(h, p) ((h)->dev.data = (p))
#define hid_parse(h) 0
#define hid_hw_start(h, m) 0
#define hid_hw_stop(h) ((void)(h))
#define hid_hw_open(h) 0
#define hid_hw_close(h) ((void)(h))
#define hid_map_usage(...) ((void)0)
#define hid_map_usage_clear(...) ((void)0)
#define hid_report_raw_event(...) 0
static inline bool hid_is_usb(const struct hid_device *h) { (void)h; return true; }
#define module_hid_driver(d) struct hid_driver *shim_##d = &d
#define MODULE_AUTHOR(x)
#define MODULE_DESCRIPTION(x)
#define MODULE_LICENSE(x)
#define MODULE_VERSION(x)
#define MODULE_DEVICE_TABLE(a, b)

enum hrtimer_restart { HRTIMER_NORESTART, HRTIMER_RESTART };
struct hrtimer { enum hrtimer_restart (*function)(struct hrtimer *); };
#define HRTIMER_MODE_REL 0
#define CLOCK_MONOTONIC_ 1
#define hrtimer_setup(t, f, c, m) ((t)->function = (f))
#define hrtimer_init(...) ((void)0)
#define hrtimer_cancel(t) ((void)(t))
#define hrtimer_forward_now(t, k) ((void)(t))
#define hrtimer_start_range_ns(...) ((void)0)
#define ms_to_ktime(x) (x)
#define NSEC_PER_MSEC 1000000L
#define KERNEL_VERSION(a, b, c) (((a) << 16) + ((b) << 8) + (c))
#define LINUX_VERSION_CODE KERNEL_VERSION(6, 13, 0)
#define DMI_SYS_VENDOR 1
#define DMI_PRODUCT_NAME 2
#define DMI_PRODUCT_SERIAL 3
const char *dmi_get_system_info(int field);
#endif
