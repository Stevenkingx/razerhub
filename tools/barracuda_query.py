#!/usr/bin/env python3
"""Read-only queries to Razer Barracuda X Chroma dongle (1532:0574) via /dev/hidraw0.
Only GET commands (cmd byte high bit clear) taken from Synapse 6555.js are sent."""
import os, sys, time, select, fcntl, array

DEV = sys.argv[1] if len(sys.argv) > 1 else "/dev/hidraw0"
TID = 0x60

# (name, cmd, expected_len, target) target: 0x80 = forwarded to headset (default class), 0x00 = dongle
GETS = [
    ("Get Serial Number",            0x00, 15, 0x80),
    ("Get Edition ID",               0x01, 1,  0x80),
    ("Get Firmware Version",         0x02, 24, 0x80),
    ("Get Firmware Version (dongle)",0x02, 24, 0x00),
    ("Get Product Information",      0x03, 2,  0x80),
    ("Get Hardware ID",              0x04, 1,  0x80),
    ("Get Preset EQ Index",          0x13, 1,  0x80),
    ("Get Customer EQ Band",         0x15, 10, 0x80),
    ("Get Sidetone status",          0x18, 1,  0x80),
    ("Get Sidetone Volume",          0x19, 1,  0x80),
    ("Get wireless Connection Status",0x20, 1, 0x00),
    ("Get Battery Status",           0x21, 1,  0x80),
    ("Get charging status",          0x2A, 1,  0x80),
    ("Get Auto power off Status",    0x2C, 1,  0x80),
    ("Get Chroma Effect Mode",       0x40, 255,0x80),
    ("Get Chroma Effect Brightness", 0x41, 1,  0x80),
    ("Get Chroma WDL (0x43)",        0x43, 1,  0x80),
    ("Get Mic Status",               0x55, 1,  0x80),
]

def build(cmd, target, data=b""):
    p = bytearray(64)
    p[0] = 0x02; p[1] = 0x00; p[2] = TID
    hdr = bytes([cmd, 0x00, 0x00])
    p[6] = len(hdr) + len(data) + 1
    p[7] = 0; p[8] = 0; p[9] = target
    p[10:13] = hdr
    p[13:13+len(data)] = data
    x = 0
    for b in p[:62]:
        x ^= b
    p[62] = x
    return bytes(p)

def hx(b):
    return " ".join(f"{v:02x}" for v in b)

def last_nonzero(b):
    n = len(b)
    while n > 0 and b[n-1] == 0:
        n -= 1
    return b[:max(n, 16)]

def main():
    fd = os.open(DEV, os.O_RDWR)
    # drain pending
    while select.select([fd], [], [], 0.05)[0]:
        os.read(fd, 64)
    for name, cmd, exp, tgt in GETS:
        pkt = build(cmd, tgt)
        os.write(fd, pkt)
        print(f"## {name}  cmd=0x{cmd:02x} target=0x{tgt:02x}")
        print(f"   TX: {hx(last_nonzero(pkt))} ... [62]={pkt[62]:02x}")
        deadline = time.time() + 1.0
        got = False
        while time.time() < deadline:
            r, _, _ = select.select([fd], [], [], 0.2)
            if not r:
                continue
            resp = os.read(fd, 64)
            tag = ""
            if len(resp) >= 13 and resp[0] == 2 and resp[2] == TID and resp[10] == cmd and resp[11] == 1:
                tag = "MATCH"
            print(f"   RX({len(resp)}) {tag}: {hx(last_nonzero(resp))} ... [62]={resp[62] if len(resp)>62 else -1:02x}")
            if tag:
                chk = 0
                for b in resp[:62]: chk ^= b
                n = resp[12]
                data = resp[13:13+n]
                print(f"   status=0x{resp[1]:02x} len=0x{n:02x} data={hx(data)} checksum_ok={chk==resp[62]}")
                got = True
                break
        if not got:
            print("   (no matching response)")
        time.sleep(0.05)
    os.close(fd)

if __name__ == "__main__":
    main()
