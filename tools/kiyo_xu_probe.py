#!/usr/bin/env python3
"""Read-only UVC XU probe: only GET_* requests (no SET_CUR)."""
import fcntl, struct, ctypes, sys, os, errno
UVCIOC_CTRL_QUERY = 0xC0107521
GET = {'CUR':0x81,'MIN':0x82,'MAX':0x83,'RES':0x84,'LEN':0x85,'INFO':0x86,'DEF':0x87}
def q(fd, unit, sel, query, size):
    buf = ctypes.create_string_buffer(size)
    arg = struct.pack('BBBxH2xQ', unit, sel, query, size, ctypes.addressof(buf))
    b = bytearray(arg)
    fcntl.ioctl(fd, UVCIOC_CTRL_QUERY, b, True)
    return buf.raw[:size]
dev = sys.argv[1] if len(sys.argv) > 1 else '/dev/video0'
fd = os.open(dev, os.O_RDWR)
for unit in (2, 6):
    for sel in range(1, 17):
        try:
            info = q(fd, unit, sel, GET['INFO'], 1)[0]
        except OSError as e:
            print(f'unit {unit} sel {sel:2d}: GET_INFO err {errno.errorcode.get(e.errno, e.errno)}'); continue
        try:
            ln = struct.unpack('<H', q(fd, unit, sel, GET['LEN'], 2))[0]
        except OSError as e:
            print(f'unit {unit} sel {sel:2d}: info=0x{info:02x} GET_LEN err {errno.errorcode.get(e.errno)}'); continue
        out = [f'unit {unit} sel {sel:2d}: info=0x{info:02x} (get={info&1} set={(info>>1)&1}) len={ln}']
        for name in ('CUR','DEF','MIN','MAX','RES'):
            if name != 'CUR' and name != 'DEF' and ln > 8: pass
            try:
                out.append(f'    {name}: {q(fd, unit, sel, GET[name], ln).hex(" ")}')
            except OSError as e:
                out.append(f'    {name}: err {errno.errorcode.get(e.errno, e.errno)}')
        print('\n'.join(out))
os.close(fd)
