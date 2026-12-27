# RazerHub

Configure Razer hardware on Linux with the Synapse 4 features that so far only existed on Windows,
especially **Kiyo webcams** and **headsets**. Keyboards, mice and mousepads go through OpenRazer.

| Device | What you can configure |
|---|---|
| **Kiyo V2** (1532:0e0b) | Image presets (Default/Cool/Vibrant/Warm), HDR + mode, field of view, hardware mirror, 2D/3D noise reduction, metering, EV, ISO, 32-step shutter, face-detection AF, low-light AF, tracking sensitivity, 5 view presets (zoom/pan/tilt), mic noise reduction + Crystal Clear Voice, adaptive MJPEG, save to flash, every UVC control, live preview. |
| **Barracuda X Chroma** (1532:0574) | Battery/charging/link, headphone and mic volume, sidetone + level, 10-band hardware EQ with presets, brightness, hardware effects, **per-LED software effects** (Starlight, Fire, Audio meter, 2-color Breathing, Wave), auto power-off. |
| Keyboards / mice / mousepads | All OpenRazer effects (static, breathing 1/2/random, spectrum, wave + direction, reactive, ripple, starlight 1/2/random), software effects (Fire, Audio meter, Starlight on mice…), logo/scroll-wheel zones, DPI + up to 10 DPI stages, polling rate, scroll mode / smart-reel / acceleration, battery, low-battery warning, sleep timer, keyswitch optimization, game mode. |
| Other headsets and webcams | BlackShark V2 HyperSpeed, BlackShark V2 Pro (2023) and Kiyo Pro, **experimental**: written from public notes, see [docs/headsets.md](docs/headsets.md). Volume and microphone controls for any Razer USB audio device. |
| Anything else from Razer | Detected when plugged in, with what is missing to use it (OpenRazer, Secure Boot…) or a ready-made hardware report. |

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
* **Secure Boot & anti-cheat assistant** (Fedora): replaces the locally built OpenRazer and NVIDIA drivers with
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

**What comes from others:** [OpenRazer](https://openrazer.github.io), the driver for keyboards, mice and mousepads, is
installed from that project's own repository. Qt for Python comes from your distribution, or from PyPI when it does not
have it.

From the source: `./install.sh`, or build the installer with `installer/build.sh`.

## Notes

* The Kiyo V2 offers 1440p/4K only on a USB 3 port; on USB 2.0 (480 Mbps) it stops at 1080p. RazerHub warns you.
* Some Kiyo settings (HDR, field of view, MJPEG) may require stopping the preview; Synapse does the same.
* Software lighting effects run while RazerHub is open or in the tray.
* OpenRazer copies each effect to all your devices by default. RazerHub pauses that while it changes one, so every
  device keeps its own settings.
* Changing the Kiyo's mic noise reduction makes the camera save to flash and restart, like in Synapse.
* Factory reset, reboot and firmware commands are not exposed.
* The headings use [Saira Semi Condensed](https://github.com/Omnibus-Type/Saira) (SIL Open Font License, included in
  `razerhub/assets/fonts`). The device drawings and the icon are RazerHub's own.

## License and names

RazerHub is free software under the [GPL, version 3 or later](LICENSE). See [CONTRIBUTING.md](CONTRIBUTING.md) to help.

This is a community project. It is not made, endorsed or supported by Razer Inc. Razer, Synapse, Chroma and the product
names are trademarks of Razer Inc., used here to say which hardware works. OpenRazer is a separate project.
