#!/usr/bin/env bash
# RazerHub installer: OpenRazer + RazerHub + menu entry, desktop icon, tray at login.
#
#   ./install.sh                 install everything (asks for sudo when needed)
#   ./install.sh --no-openrazer  skip OpenRazer (webcam/headset only)
#   ./install.sh --uninstall     remove RazerHub (leaves OpenRazer and your profiles)
#   ./install.sh --dry-run       print the commands without running them
set -euo pipefail

APP=razerhub
PREFIX=/opt/razerhub
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WITH_OPENRAZER=1 DRY=0 MODE=install

for arg in "$@"; do
  case "$arg" in
    --no-openrazer) WITH_OPENRAZER=0 ;;
    --uninstall) MODE=uninstall ;;
    --dry-run) DRY=1 ;;
    -h|--help) sed -n 2,8p "$0"; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

green() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*" >&2; }
run() { if (( DRY )); then echo "+ $*"; else "$@"; fi; }
sudo_run() { if (( DRY )); then echo "+ sudo $*"; else sudo "$@"; fi; }

if [[ $EUID -eq 0 ]]; then
  echo "Run the installer as your normal user (it asks for sudo when needed)." >&2
  exit 1
fi

# --- distro detection -----------------------------------------------------------------
. /etc/os-release
FAMILY=""
for id in $ID ${ID_LIKE:-}; do
  case "$id" in
    fedora|rhel|centos|nobara|ultramarine) FAMILY=fedora; break ;;
    ubuntu|pop|linuxmint|elementary|zorin) FAMILY=ubuntu; break ;;
    debian) FAMILY=debian; break ;;
    arch|manjaro|endeavouros|cachyos|garuda) FAMILY=arch; break ;;
    opensuse*|suse|sles) FAMILY=suse; break ;;
  esac
done
[[ -n $FAMILY ]] || { warn "Unrecognized distribution ($ID). Install OpenRazer and PySide6 manually and use --no-openrazer."; FAMILY=unknown; }

install_openrazer() {
  green "Installing OpenRazer ($FAMILY)"
  case "$FAMILY" in
    fedora)
      if ! dnf repolist 2>/dev/null | grep -qi razer; then
        if dnf --version 2>/dev/null | grep -q '^dnf5'; then
          sudo_run dnf config-manager addrepo --from-repofile=https://openrazer.github.io/hardware:razer.repo
        else
          sudo_run dnf config-manager --add-repo https://openrazer.github.io/hardware:razer.repo
        fi
      fi
      sudo_run dnf install -y kernel-devel openrazer-meta ;;
    ubuntu)
      sudo_run apt-get install -y software-properties-common
      sudo_run add-apt-repository -y ppa:openrazer/stable
      sudo_run apt-get update
      sudo_run apt-get install -y openrazer-meta ;;
    debian)
      sudo_run apt-get update
      sudo_run apt-get install -y "linux-headers-$(uname -r)" openrazer-meta ;;
    arch)
      sudo_run pacman -S --needed --noconfirm linux-headers openrazer-daemon openrazer-driver-dkms python-openrazer ;;
    suse)
      local repo="openSUSE_Tumbleweed"
      [[ $ID == "opensuse-leap" ]] && repo="openSUSE_Leap_${VERSION_ID}"
      sudo_run zypper --non-interactive addrepo --refresh \
        "https://download.opensuse.org/repositories/hardware:razer/${repo}/hardware:razer.repo" || true
      sudo_run zypper --non-interactive --gpg-auto-import-keys install openrazer-meta ;;
    *) warn "Install OpenRazer manually: https://openrazer.github.io/#download"; return ;;
  esac
  # OpenRazer needs the user in "plugdev" and its daemon running in the user session.
  local group
  for group in plugdev openrazer; do  # the second one on Arch
    if getent group "$group" >/dev/null && ! id -nG "$USER" | grep -qw "$group"; then
      sudo_run gpasswd -a "$USER" "$group"
      NEED_RELOGIN=1
    fi
  done
  run systemctl --user enable --now openrazer-daemon.service 2>/dev/null || \
    warn "Could not start openrazer-daemon now; it will start at your next login."
}

install_deps() {
  green "Installing RazerHub dependencies"
  case "$FAMILY" in
    fedora) sudo_run dnf install -y python3 python3-pyside6 python3-pyudev python3-evdev python3-numpy python3-gobject \
              alsa-utils v4l-utils pipewire-utils pipewire-gstreamer pulseaudio-utils ;;
    ubuntu|debian)
      sudo_run apt-get install -y python3 python3-pyudev python3-evdev python3-numpy python3-gi gir1.2-gstreamer-1.0 \
        gstreamer1.0-pipewire pipewire-bin pulseaudio-utils alsa-utils v4l-utils python3-venv
      sudo_run apt-get install -y python3-pyside6.qtwidgets python3-pyside6.qtmultimedia \
        python3-pyside6.qtmultimediawidgets python3-pyside6.qtnetwork python3-pyside6.qtgui 2>/dev/null || true ;;
    arch) sudo_run pacman -S --needed --noconfirm python pyside6 qt6-multimedia qt6-svg python-pyudev python-evdev python-numpy python-gobject \
            gst-plugin-pipewire pipewire libpulse alsa-utils v4l-utils ;;
    suse) sudo_run zypper --non-interactive install python3 "python$(python3 -c 'import sys; print("%d%d" % sys.version_info[:2])')-pyside6" \
            python3-pyudev python3-evdev python3-numpy python3-gobject gstreamer-plugin-pipewire pipewire-tools pulseaudio-utils alsa-utils v4l-utils ;;
  esac
}

python_cmd() {
  # Prefer the system Python (sees the distro's python3-openrazer). Fall back to a venv
  # with PySide6 from pip that still inherits system site-packages.
  if (( DRY )) || python3 -c 'import PySide6.QtWidgets, PySide6.QtMultimedia, PySide6.QtNetwork' 2>/dev/null; then
    echo "python3"
    return
  fi
  warn "PySide6 is not available in your repositories; installing it with pip into $PREFIX/venv" >&2
  sudo python3 -m venv --system-site-packages "$PREFIX/venv" >&2
  sudo "$PREFIX/venv/bin/pip" install --quiet 'PySide6>=6.5' pyudev >&2
  echo "$PREFIX/venv/bin/python3"
}

desktop_dir() { xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop"; }

install_app() {
  green "Installing RazerHub into $PREFIX"
  sudo_run mkdir -p "$PREFIX"
  sudo_run rm -rf "$PREFIX/razerhub"
  sudo_run cp -r "$SRC/razerhub" "$PREFIX/"
  sudo_run find "$PREFIX/razerhub" -name __pycache__ -prune -exec rm -rf {} +
  local py; py="$(python_cmd)"
  local launcher; launcher="$(mktemp)"
  cat >"$launcher" <<EOF
#!/bin/sh
PYTHONPATH="$PREFIX\${PYTHONPATH:+:\$PYTHONPATH}" exec $py -m razerhub "\$@"
EOF
  sudo_run install -m 755 "$launcher" /usr/local/bin/$APP
  rm -f "$launcher"

  green "Icons, application menu entry and udev rule"
  for png in "$SRC"/razerhub/assets/icons/razerhub-*.png; do
    size="${png##*-}"; size="${size%.png}"
    sudo_run install -Dm644 "$png" "/usr/share/icons/hicolor/${size}x${size}/apps/$APP.png"
  done
  sudo_run install -Dm644 "$SRC/razerhub/assets/razerhub.svg" "/usr/share/icons/hicolor/scalable/apps/$APP.svg"
  sudo_run gtk-update-icon-cache -q -t /usr/share/icons/hicolor 2>/dev/null || true
  sudo_run install -Dm644 "$SRC/packaging/razerhub.desktop" /usr/share/applications/$APP.desktop
  sudo_run install -Dm644 "$SRC/packaging/razerhub-shortcuts.desktop" /usr/share/kglobalaccel/razerhub-shortcuts.desktop
  sudo_run install -Dm644 "$SRC/packaging/70-razerhub.rules" /etc/udev/rules.d/70-razerhub.rules
  # Key remapping/macros and "lights off when idle" read input devices: join the "input" group.
  if getent group input >/dev/null && ! id -nG "$USER" | grep -qw input; then
    sudo_run gpasswd -a "$USER" input
    NEED_RELOGIN=1
  fi
  sudo_run udevadm control --reload
  sudo_run udevadm trigger --subsystem-match=hidraw --subsystem-match=video4linux

  green "System tray at login and desktop shortcut"
  run install -Dm644 "$SRC/packaging/razerhub-autostart.desktop" "$HOME/.config/autostart/$APP.desktop"
  local desk; desk="$(desktop_dir)"
  if [[ -d $desk ]]; then
    run install -m755 "$SRC/packaging/razerhub.desktop" "$desk/$APP.desktop"
    run gio set "$desk/$APP.desktop" metadata::trusted true 2>/dev/null || true
  fi
  run update-desktop-database -q "$HOME/.local/share/applications" 2>/dev/null || true
  if command -v gnome-extensions >/dev/null; then
    green "GNOME: extension that hides the shell's volume popup while RazerHub shows its own"
    ext="$HOME/.local/share/gnome-shell/extensions/razerhub-osd@ochoalabs"
    run mkdir -p "$ext"
    run cp "$SRC"/packaging/gnome-extension/razerhub-osd@ochoalabs/* "$ext/"
    run gnome-extensions enable razerhub-osd@ochoalabs 2>/dev/null || \
      warn "Log out and back in, then enable 'RazerHub OSD' in the Extensions app."
  fi
}

uninstall_app() {
  green "Uninstalling RazerHub"
  run pkill -f 'python3? -m razerhub' 2>/dev/null || true
  sudo_run rm -rf "$PREFIX" /usr/local/bin/$APP /usr/share/applications/$APP.desktop /etc/udev/rules.d/70-razerhub.rules \
    /usr/share/kglobalaccel/razerhub-shortcuts.desktop
  sudo_run find /usr/share/icons/hicolor \( -name "$APP.png" -o -name "$APP.svg" \) -delete
  sudo_run gtk-update-icon-cache -q -t /usr/share/icons/hicolor 2>/dev/null || true
  run rm -f "$HOME/.config/autostart/$APP.desktop" "$(desktop_dir)/$APP.desktop"
  run rm -rf "$HOME/.local/share/gnome-shell/extensions/razerhub-osd@ochoalabs"
  echo "Your profiles are kept in ~/.config/razerhub (delete it if you no longer want them)."
}

NEED_RELOGIN=0
if [[ $MODE == uninstall ]]; then
  uninstall_app
  exit 0
fi

if (( WITH_OPENRAZER )); then
  if python3 -c 'import openrazer.client' 2>/dev/null && systemctl --user cat openrazer-daemon.service >/dev/null 2>&1; then
    green "OpenRazer is already installed"
    run systemctl --user enable --now openrazer-daemon.service 2>/dev/null || true
  else
    install_openrazer
  fi
fi
install_deps
install_app

green "Done!"
echo "  • Open RazerHub from the application menu or the desktop icon."
echo "  • The RazerHub icon will appear in the system tray every time you log in."
if (( NEED_RELOGIN )); then
  warn "Log out and back in (or reboot) so OpenRazer can access your devices."
fi
# With Secure Boot the kernel only loads signed drivers, and one DKMS has just built is not.
if (( WITH_OPENRAZER )) && [[ $FAMILY == fedora ]] && mokutil --sb-state 2>/dev/null | grep -q enabled; then
  echo "  • Secure Boot is on. If keyboards and mice do not show up, OpenRazer's driver is not signed yet:"
  echo "    open “Secure Boot & anti-cheat” in RazerHub (or run: razerhub secureboot)."
fi
if (( ! DRY )); then
  nohup /usr/local/bin/$APP --tray >/dev/null 2>&1 &
fi
