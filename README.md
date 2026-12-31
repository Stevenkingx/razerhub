# RazerHub

Configure Razer hardware on Linux with the Synapse 4 features that so far only existed on Windows,
especially **Kiyo webcams** and **headsets**. Keyboards, mice and mousepads work through the
[OpenRazer](https://openrazer.github.io) project's driver, which comes included.

[![RazerHub in 17 seconds: the installer, the device pages and the lighting effects](docs/media/preview.webp)](https://youtu.be/OT2WkVcS8sw)

[Watch the full video on YouTube](https://youtu.be/OT2WkVcS8sw) (91 seconds, with music).

| Device | What you can configure |
|---|---|
| **Kiyo V2** (1532:0e0b) | Image presets (Default/Cool/Vibrant/Warm), HDR + mode, field of view, hardware mirror, 2D/3D noise reduction, metering, EV, ISO, 32-step shutter, face-detection AF, low-light AF, tracking sensitivity, 5 view presets (zoom/pan/tilt), mic noise reduction + Crystal Clear Voice, adaptive MJPEG, save to flash, every UVC control, live preview. |
| **Barracuda X Chroma** (1532:0574) | Battery/charging/link, headphone and mic volume, sidetone + level, 10-band hardware EQ with presets, brightness, hardware effects, **per-LED software effects** (Starlight, Fire, Audio meter, 2-color Breathing, Wave), auto power-off. |
| Keyboards / mice / mousepads | All OpenRazer effects (static, breathing 1/2/random, spectrum, wave + direction, reactive, ripple, starlight 1/2/random), software effects (Fire, Audio meter, Starlight on mice…), logo/scroll-wheel zones, DPI + up to 10 DPI stages, polling rate, scroll mode / smart-reel / acceleration, battery, low-battery warning, sleep timer, keyswitch optimization; game mode with OpenRazer's kernel driver. |
| Other headsets and webcams | BlackShark V2 HyperSpeed, BlackShark V2 Pro (2023) and Kiyo Pro, **experimental**: written from public notes, see [docs/headsets.md](docs/headsets.md). Volume and microphone controls for any Razer USB audio device. |
| Anything else from Razer | Detected when plugged in, with what is missing to use it or a ready-made hardware report. |

Also:
* **Ambient Awareness** (screen colors on your LEDs, via the Wayland screen-cast portal) and Audio meter, Fire, Starlight…
* **Switch off lighting** after 1–15 min idle or when the screen locks (tray menu).
* **Virtual 7.1 surround** and **microphone EQ** (Mic boost / Broadcast / Conference / Custom) as PipeWire devices.
* **Key remapping, macros and Hypershift** for keyboards and mice (evdev/uinput).
* **Kiyo view presets on hotkeys**: `razerhub view 1..5`, bound to Meta+Ctrl+1..5 on KDE.
* Synapse's 40-color palette, per-device profiles, a system-tray icon that re-applies profiles on hotplug, and a
  Razer-style on-screen display for volume, mic mute, profile and lighting changes, and for the DPI when you press
  the mouse's DPI button.
* A window that shows each device wearing the lights it has right now, with its settings in tabs. While it is open,
  RazerHub draws the animated effects itself, so the pictures and the devices show the very same colors (can be
  turned off in Settings). Reactive and Ripple stay with the keyboard: only it knows which keys you press.
* **No kernel driver needed**: OpenRazer's driver runs as an ordinary program, so there is nothing to compile, no key
  to enroll for Secure Boot and no restart. See [below](#keyboards-mice-and-mousepads).
* **Firmware updates**: once a week RazerHub looks for newer firmware for the connected devices and asks what to do. See
  [below](#firmware-updates).
* **Secure Boot & anti-cheat assistant** (Fedora): replaces locally built NVIDIA and OpenRazer kernel drivers with
  signed ones, so Secure Boot stays on and games with Easy Anti-Cheat (Fortnite) start. It guides you through the
  firmware's blue screen and carries on after each restart. See [docs/secure-boot-anticheat.md](docs/secure-boot-anticheat.md).

## Usage

```bash
python3 -m razerhub                  # GUI
python3 -m razerhub --tray           # start in the system tray
python3 -m razerhub list
python3 -m razerhub show webcam
python3 -m razerhub set webcam hdr on
python3 -m razerhub set headset eq_preset Game
python3 -m razerhub profile webcam save Streaming
python3 -m razerhub osd --demo       # preview the on-screen display
python3 -m razerhub firmware         # installed and published firmware versions
python3 -m razerhub language es      # language of the windows and popups ("system" follows the desktop)
python3 -m razerhub secureboot       # Secure Boot & anti-cheat assistant (status: add "status")
```

## Install

Download `razerhub-installer-…-x86_64.tar.gz` from [Releases](https://github.com/Stevenkingx/razerhub/releases), extract it and open `razerhub-installer`. If your file manager does not
start programs, open a terminal in that folder and type `./razerhub-installer`.

It finds your Razer devices, tells you what it is going to install and why, asks for your password once, and leaves
RazerHub in the application menu and the system tray. With Secure Boot on, it shows what to do. The same file updates
RazerHub, repairs it or removes it. Without a window: `./razerhub-installer --cli` (`--help` lists the options).

For Fedora, Ubuntu, Debian, Arch, openSUSE Tumbleweed and distributions based on them, on x86-64. Not yet for systems
with read-only system files (Silverblue, Bazzite, SteamOS).

**What comes from others:** the driver for keyboards, mice and mousepads is the work of
[OpenRazer](https://openrazer.github.io) and its contributors, included unchanged with its license
([third_party/openrazer](third_party/openrazer)). Qt for Python comes from your distribution, or from PyPI when it does
not have it.

From the source: `./install.sh`, or build the installer with `installer/build.sh`. To run it without installing,
compile the driver first: `make -C native` (needs a C compiler).

## Reporting a device

Every Razer device has **Report it on GitHub**: on its page when it is not supported, in its About tab when it is. The
form opens in your browser, filled in; nothing is sent until you send it. The details are the model, its technical
description, and the versions of RazerHub and Linux, without serial numbers. With **Also ask the device what it answers
to** RazerHub sends it a short list of known questions, none of which changes it, and adds the answers. In the terminal:
`razerhub report DEVICE --ask`.

## Languages

English, Spanish, Brazilian Portuguese, French, German and Italian. The installer opens in the language of your system
and lets you choose another one; in RazerHub it is Settings > Language. The command line speaks English.

Each language is one file, [razerhub/locale](razerhub/locale), with the English text on the left and the translation on
the right. Corrections from native speakers are welcome, above all in the firmware warnings and the Secure Boot steps.
To change a language, edit its file and run `python3 tools/translations.py`, which finds missing texts and mistakes. To
add one, add its name to `razerhub/i18n.py` and `installer/src/lang.rs`, then run
`python3 tools/translations.py update <code>` to get the file with every text to translate.

## Firmware updates

Once a week RazerHub downloads [a list of versions](razerhub/data/firmware.json) from this repository and compares it
with the connected devices. Nothing about you or your devices is sent, and it can be turned off in Settings. When there
is something newer a popup asks what to do; nothing is installed without reading the risks and agreeing. Settings can also
install the current version again.

RazerHub does not contain Razer's firmware. It downloads Razer's own updater from Razer's server, checks that it is
exactly the known file, takes the firmware out without running the program, and sends it to the device in the same way
that updater does. A popup with the percentage stays on screen until it is done.

Installing is only offered for models on which it has been tried:

* **Basilisk V3 Pro** (mouse and wireless dongle, 3.00.01): about a minute each. Drawings show how to get the device
  ready. Everything is read back before the device starts it, and an interrupted update can be started again.
* **Kiyo V2** (1.0.2.3): about five minutes, during which no program can use the camera. The camera checks what it
  received by itself. What an interruption does to it has not been tried.

For the others RazerHub tells you about new versions and links to Razer's page.

## Keyboards, mice and mousepads

OpenRazer is normally a kernel module, compiled on each computer. With Secure Boot on it has to be signed with a key
made there, and the anti-cheat of games such as Fortnite does not accept computers with such a key. RazerHub runs the
same driver code as an ordinary program that talks to the devices through `/dev/hidraw`. It supports the same devices,
and other OpenRazer applications keep working with it.

What only the kernel module can do: block Alt+Tab, Alt+F4 and the Super key in game mode. If you want that, or a device
does not work without it, choose *OpenRazer's kernel driver* in the installer. If the module is already loaded, RazerHub
uses it. `RAZERHUB_DRIVER=direct` or `=kernel` before the command decides otherwise.

## Notes

* The Kiyo V2 offers 1440p/4K only on a USB 3 port; on USB 2.0 (480 Mbps) it stops at 1080p. RazerHub warns you.
* Some Kiyo settings (HDR, field of view, MJPEG) may require stopping the preview; Synapse does the same.
* Software lighting effects run while RazerHub is open or in the tray.
* OpenRazer copies each effect to all your devices by default. RazerHub pauses that while it changes one, so every
  device keeps its own settings.
* Changing the Kiyo's mic noise reduction makes the camera save to flash and restart, like in Synapse.
* Factory reset and reboot commands are not exposed.
* The headings use [Saira Semi Condensed](https://github.com/Omnibus-Type/Saira) (SIL Open Font License, included in
  `razerhub/assets/fonts`). The device drawings and the icon are RazerHub's own.

## License and names

RazerHub is free software under the [GPL, version 3 or later](LICENSE). See [CONTRIBUTING.md](CONTRIBUTING.md) to help.

This is a community project. It is not made, endorsed or supported by Razer Inc. Razer, Synapse, Chroma and the product
names are trademarks of Razer Inc., used here to say which hardware works. OpenRazer is a separate project.
