# Headsets and webcams beyond our own

RazerHub was developed on a Barracuda X Chroma and a Kiyo V2. The models below were added from
other projects' published notes and **have not been tried by us on the real device**. RazerHub marks
them "Experimental".

| Device | USB ID | Source of the protocol |
| --- | --- | --- |
| BlackShark V2 HyperSpeed (receiver / cable) | 1532:0565, 0566 / 056e | [razer-blackshark-v2-hyperspeed-webhid](https://github.com/justik13/razer-blackshark-v2-hyperspeed-webhid) (MIT) |
| BlackShark V2 Pro 2023 (receiver) | 1532:0555 | [blackshark-v2-pro-linux](https://github.com/Dalto169/blackshark-v2-pro-linux) (GPL-2.0) |
| Kiyo Pro | 1532:0e05 | [cameractrls](https://github.com/soyersoyer/cameractrls) (LGPL-3.0-or-later) |

We used the facts (frame layout, command numbers, value ranges) and wrote our own code.

## One command set, two envelopes

Both headset families use the command numbers of our Barracuda (`0x21` battery, `0x18` sidetone,
`0x15` equalizer bands, `+0x80` to write). They differ in the frame around them:

- Barracuda, BlackShark V2 HyperSpeed: length at 5, target at 8, command at 9, XOR at 62.
- BlackShark V2 Pro: `02 80 len .. "PA" 08 .. type cmd 00 count data`, no checksum. The receiver must be
  switched to "remote" (`PA 0e .. 02 e1 01`) before each request and back afterwards.

## What keeps an untested model safe

- On connecting, RazerHub only sends read commands (plus the V2 Pro's remote/local switch), and shows
  only the settings the headset answered for.
- Nothing is written until the user changes a setting. No firmware commands exist in the code.
- Other headsets are only asked if they have the same vendor interface (usage page `0xff14`).
- The BlackShark V2 HyperSpeed stores equalizer bands 5 dB lower than written. The difference is
  measured by reading the first write back, not assumed.

## Adding another one

Use the "Report it on GitHub" button (or "Copy the device's details"). The HID descriptor in the
report usually tells which family a headset belongs to.
