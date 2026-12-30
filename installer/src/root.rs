//! The part that runs as administrator: `razerhub-installer root install|uninstall [options]`.
//! It reports to the window (or terminal) that started it, one JSON object per line.
use crate::{lang::{self, t, tf}, system::{self, Family, System, has, ok, output, read}};
use serde_json::json;
use std::{
    fs,
    io::{BufRead, BufReader},
    os::unix::fs::PermissionsExt,
    path::Path,
    process::{Command, Stdio},
};

const PREFIX: &str = "/opt/razerhub";
const LAUNCHER: &str = "/usr/local/bin/razerhub";
static PAYLOAD: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/payload.tar.gz"));
/// Typed once on the firmware's blue screen. Digits are in the same place on every keyboard.
pub const MOK_PASSWORD: &str = "12345678";

type Result<T = ()> = std::result::Result<T, String>;

fn say(kind: &str, text: &str) {
    println!("{}", json!({ kind: text }));
}

struct Root {
    system: System,
    dry: bool,
}

impl Root {
    fn sh(&self, args: &[&str]) -> Result {
        say("log", &format!("$ {}", args.join(" ")));
        if self.dry {
            return Ok(());
        }
        let mut child = Command::new(args[0]).args(&args[1..])
            .env("DEBIAN_FRONTEND", "noninteractive").env("NEEDRESTART_MODE", "a").env("LC_ALL", "C.UTF-8")
            .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped())
            .spawn().map_err(|e| format!("{}: {e}", args[0]))?;
        let stderr = child.stderr.take().unwrap();
        let errors = std::thread::spawn(move || {
            let mut last = String::new();
            for line in BufReader::new(stderr).split(b'\n').map_while(|l| l.ok()) {
                let line = String::from_utf8_lossy(&line).trim().to_string();
                if !line.is_empty() {
                    say("log", &line);
                    last = line;
                }
            }
            last
        });
        for line in BufReader::new(child.stdout.take().unwrap()).split(b'\n').map_while(|l| l.ok()) {
            let line = String::from_utf8_lossy(&line);
            if !line.trim().is_empty() {
                say("log", line.trim_end());
            }
        }
        let status = child.wait().map_err(|e| e.to_string())?;
        let last = errors.join().unwrap_or_default();
        if status.success() {
            return Ok(());
        }
        let what = args.iter().take(3).copied().collect::<Vec<_>>().join(" ");
        Err(if last.is_empty() { format!("“{what}” failed") } else { format!("“{what}” failed: {last}") })
    }

    /// For what is good to have but not worth stopping for.
    fn try_sh(&self, args: &[&str]) -> bool {
        self.sh(args).is_ok()
    }

    fn install_packages(&self, names: &[&str]) -> Result {
        let base: &[&str] = match self.system.family {
            Family::Fedora => &["dnf", "install", "-y"],
            Family::Ubuntu | Family::Debian => &["apt-get", "-o", "DPkg::Lock::Timeout=180", "-o", "Dpkg::Options::=--force-confold", "install", "-y"],
            Family::Arch => &["pacman", "-S", "--needed", "--noconfirm"],
            Family::Suse => &["zypper", "--non-interactive", "--gpg-auto-import-keys", "install", "--no-confirm"],
            Family::Unknown => return Err("unknown distribution".into()),
        };
        self.sh(&[base, names].concat()).map_err(|e| {
            if self.system.family == Family::Arch {
                tf("{reason}. Update your system first (sudo pacman -Syu), restart and try again.", &[("reason", &e)])
            } else {
                e
            }
        })
    }

    fn refresh(&self) -> Result {
        match self.system.family {
            Family::Ubuntu | Family::Debian => self.sh(&["apt-get", "-o", "DPkg::Lock::Timeout=180", "update"]),
            _ => Ok(()),
        }
    }

    fn write(&self, path: &str, text: &str) -> Result {
        say("log", &format!("write {path}"));
        if self.dry {
            return Ok(());
        }
        if let Some(dir) = Path::new(path).parent() {
            fs::create_dir_all(dir).map_err(|e| format!("{path}: {e}"))?;
        }
        fs::write(path, text).map_err(|e| format!("{path}: {e}"))
    }

    // ---------------------------------------------------------------- steps

    fn dependencies(&self) -> Result {
        self.refresh()?;
        match self.system.family {
            Family::Fedora => self.install_packages(&[
                "python3", "python3-pyside6", "python3-pyudev", "python3-evdev", "python3-numpy", "python3-gobject",
                "python3-dbus", "alsa-utils", "v4l-utils", "pipewire-utils", "pipewire-gstreamer", "pulseaudio-utils", "mokutil",
            ])?,
            Family::Ubuntu | Family::Debian => {
                self.install_packages(&[
                    "python3", "python3-venv", "python3-pyudev", "python3-evdev", "python3-numpy", "python3-gi", "python3-dbus",
                    "gir1.2-gstreamer-1.0", "gstreamer1.0-pipewire", "pipewire-bin", "pulseaudio-utils", "alsa-utils",
                    "v4l-utils", "mokutil",
                    // What Qt loads. A desktop has most of it, but not every desktop has all.
                    "libegl1", "libgl1", "libglib2.0-0", "libdbus-1-3", "libfontconfig1", "libpulse0", "libxkbcommon0",
                    "libxkbcommon-x11-0", "libxcb-cursor0", "libxcb-icccm4", "libxcb-image0", "libxcb-keysyms1",
                    "libxcb-render-util0", "libxcb-shape0", "libxcb-xkb1", "libxrandr2", "libva2", "libva-drm2",
                    "libva-x11-2", "libdrm2", "libwayland-client0", "libwayland-cursor0", "libwayland-egl1",
                ])?;
                // Newer releases have Qt for Python; for the others it comes from PyPI, further down.
                if !output("apt-cache", &["policy", "python3-pyside6.qtwidgets"]).is_empty() {
                    self.try_sh(&["apt-get", "install", "-y", "python3-pyside6.qtwidgets", "python3-pyside6.qtgui",
                        "python3-pyside6.qtmultimedia", "python3-pyside6.qtmultimediawidgets", "python3-pyside6.qtnetwork"]);
                }
            }
            Family::Arch => self.install_packages(&[
                "python", "pyside6", "qt6-multimedia", "qt6-svg", "python-pyudev", "python-evdev", "python-numpy", "python-gobject", "python-dbus",
                "gst-plugin-pipewire", "libpulse", "alsa-utils", "v4l-utils",
            ])?,
            Family::Suse => {
                self.install_packages(&[
                    "python3", "python3-pip", "python3-pyudev", "python3-evdev", "python3-numpy", "python3-gobject", "python3-dbus-python",
                    "gstreamer-plugin-pipewire", "pipewire-tools", "pulseaudio-utils", "alsa-utils", "v4l-utils",
                    "libxcb-cursor0", "libgthread-2_0-0", "Mesa-libGL1", "Mesa-libEGL1", "mokutil",
                ])?;
                // Named after the Python version, unlike the others. Leap may not have it: see application().
                let version = output("python3", &["-c", "import sys; print('%d%d' % sys.version_info[:2])"]);
                self.try_sh(&["zypper", "--non-interactive", "install", "--no-confirm", &format!("python{version}-pyside6")]);
            }
            Family::Unknown => {}
        }
        Ok(())
    }

    fn openrazer(&self) -> Result {
        let release = output("uname", &["-r"]);
        match self.system.family {
            Family::Fedora => {
                let repo = "https://openrazer.github.io/hardware:razer.repo";
                if !output("dnf", &["repolist"]).to_lowercase().contains("razer") {
                    if output("dnf", &["--version"]).starts_with("dnf5") {
                        self.sh(&["dnf", "config-manager", "addrepo", &format!("--from-repofile={repo}")])?;
                    } else {
                        self.sh(&["dnf", "config-manager", "--add-repo", repo])?;
                    }
                }
                self.try_sh(&["dnf", "install", "-y", &format!("kernel-devel-uname-r = {release}")]);
                self.install_packages(&["kernel-devel", "openrazer-meta"])?;
            }
            Family::Ubuntu => {
                self.install_packages(&["software-properties-common"])?;
                self.try_sh(&["add-apt-repository", "-y", "ppa:openrazer/stable"]);
                self.refresh()?;
                self.try_sh(&["apt-get", "install", "-y", &format!("linux-headers-{release}")]);
                self.signing_key();
                self.install_packages(&["openrazer-meta"])?;
            }
            Family::Debian => {
                self.install_packages(&["curl", "ca-certificates"])?;
                let repo = format!("https://download.opensuse.org/repositories/hardware:/razer/Debian_{}/", self.system.version_id);
                let key = "/etc/apt/keyrings/openrazer.asc";
                let _ = fs::create_dir_all("/etc/apt/keyrings");
                // Debian has OpenRazer too, but keeps the version of the day it was released.
                if self.try_sh(&["curl", "-fsSL", "-o", key, &format!("{repo}Release.key")]) {
                    self.write("/etc/apt/sources.list.d/openrazer.list", &format!("deb [signed-by={key}] {repo} /\n"))?;
                }
                self.refresh()?;
                self.try_sh(&["apt-get", "install", "-y", &format!("linux-headers-{release}")]);
                self.install_packages(&["openrazer-meta"])?;
            }
            Family::Arch => {
                let mut names: Vec<String> = fs::read_dir("/usr/lib/modules").into_iter().flatten().flatten()
                    .map(|e| read(e.path().join("pkgbase"))).filter(|b| !b.is_empty())
                    .map(|b| format!("{b}-headers")).collect();
                if names.is_empty() {
                    names.push("linux-headers".into());
                }
                names.extend(["openrazer-daemon", "openrazer-driver-dkms", "python-openrazer"].map(String::from));
                self.install_packages(&names.iter().map(String::as_str).collect::<Vec<_>>())?;
            }
            Family::Suse => {
                let dir = match self.system.id.as_str() {
                    "opensuse-leap" => format!("openSUSE_Leap_{}", self.system.version_id),
                    "opensuse-slowroll" => "openSUSE_Slowroll".into(),
                    _ => "openSUSE_Tumbleweed".into(),
                };
                if !output("zypper", &["repos"]).to_lowercase().contains("razer") {
                    self.sh(&["zypper", "--non-interactive", "addrepo", "--refresh",
                        &format!("https://download.opensuse.org/repositories/hardware:razer/{dir}/hardware:razer.repo")])?;
                }
                self.install_packages(&["kernel-default-devel", "openrazer-meta"])?;
                self.try_sh(&["systemctl", "enable", "dkms.service"]);
            }
            Family::Unknown => return Err("unknown distribution".into()),
        }
        Ok(())
    }

    /// Ubuntu signs what DKMS builds with this key. It has to exist before the driver is built.
    fn signing_key(&self) {
        if self.system.secure_boot && has("update-secureboot-policy") {
            self.try_sh(&["update-secureboot-policy", "--new-key"]);
        }
    }

    fn application(&self) -> Result {
        if self.dry {
            say("log", &format!("unpack the application into {PREFIX}"));
            return Ok(());
        }
        let e = |e: std::io::Error| format!("{PREFIX}: {e}");
        let fresh = format!("{PREFIX}/.new");
        let _ = fs::remove_dir_all(&fresh);
        fs::create_dir_all(&fresh).map_err(e)?;
        let mut archive = tar::Archive::new(flate2::read::GzDecoder::new(PAYLOAD));
        archive.set_preserve_ownerships(false);
        archive.unpack(&fresh).map_err(e)?;
        for part in ["razerhub", "packaging", "vendor"] {
            let _ = fs::remove_dir_all(format!("{PREFIX}/{part}"));
            fs::rename(format!("{fresh}/{part}"), format!("{PREFIX}/{part}")).map_err(e)?;
        }
        fs::remove_dir_all(&fresh).map_err(e)?;
        let _ = Command::new("chmod").args(["-R", "u=rwX,go=rX", PREFIX]).status();
        self.write(&format!("{PREFIX}/VERSION"), env!("RAZERHUB_VERSION"))?;

        let qt = "import PySide6.QtWidgets, PySide6.QtMultimedia, PySide6.QtMultimediaWidgets, PySide6.QtNetwork";
        let venv = format!("{PREFIX}/venv/bin/python3");
        let python = if ok("python3", &["-c", qt]) {
            "python3".to_string()
        } else {
            if !ok(&venv, &["-c", qt]) {
                say("log", "Qt for Python is not in this distribution's repositories; getting it from PyPI");
                self.sh(&["python3", "-m", "venv", "--clear", "--system-site-packages", &format!("{PREFIX}/venv")])?;
                self.sh(&[&venv, "-m", "pip", "install", "--disable-pip-version-check", "--progress-bar", "off", "PySide6_Addons>=6.5"])?;
                if !ok(&venv, &["-c", qt]) {
                    return Err(tf("Qt for Python does not start: {reason}", &[("reason", &self.why(&venv, qt))]));
                }
            }
            venv
        };
        self.write(LAUNCHER, &format!(
            "#!/bin/sh\nPYTHONPATH=\"{PREFIX}${{PYTHONPATH:+:$PYTHONPATH}}\" exec {python} -m razerhub \"$@\"\n"))?;
        fs::set_permissions(LAUNCHER, fs::Permissions::from_mode(0o755)).map_err(e)?;

        let copy = |from: &str, to: &str| -> Result {
            say("log", &format!("install {to}"));
            fs::create_dir_all(Path::new(to).parent().unwrap()).map_err(|e| format!("{to}: {e}"))?;
            fs::copy(format!("{PREFIX}/{from}"), to).map(|_| ()).map_err(|e| format!("{to}: {e}"))
        };
        for size in [16, 22, 24, 32, 48, 64, 128, 256, 512] {
            copy(&format!("razerhub/assets/icons/razerhub-{size}.png"),
                 &format!("/usr/share/icons/hicolor/{size}x{size}/apps/razerhub.png"))?;
        }
        copy("razerhub/assets/razerhub.svg", "/usr/share/icons/hicolor/scalable/apps/razerhub.svg")?;
        copy("packaging/razerhub.desktop", "/usr/share/applications/razerhub.desktop")?;
        copy("packaging/razerhub-shortcuts.desktop", "/usr/share/kglobalaccel/razerhub-shortcuts.desktop")?;
        copy("packaging/70-razerhub.rules", "/etc/udev/rules.d/70-razerhub.rules")?;
        if has("gtk-update-icon-cache") {
            self.try_sh(&["gtk-update-icon-cache", "-q", "-t", "/usr/share/icons/hicolor"]);
        }
        Ok(())
    }

    fn why(&self, python: &str, code: &str) -> String {
        Command::new(python).args(["-c", code]).output().ok()
            .and_then(|o| String::from_utf8_lossy(&o.stderr).trim().lines().last().map(str::to_string)).unwrap_or_default()
    }

    /// True when the user has to log in again.
    fn access(&self, user: &str, openrazer: bool) -> Result<bool> {
        let mut again = false;
        // OpenRazer's own group is "plugdev", except on Arch.
        let groups = if openrazer { &["plugdev", "openrazer", "input"][..] } else { &["input"] };
        for group in groups {
            let exists = !output("getent", &["group", group]).is_empty();
            if exists && !output("id", &["-nG", user]).split_whitespace().any(|g| g == *group) {
                self.sh(&["usermod", "-aG", group, user])?;
                again = true;
            }
        }
        self.try_sh(&["udevadm", "control", "--reload"]);
        self.try_sh(&["udevadm", "trigger", "--subsystem-match=hidraw", "--subsystem-match=video4linux"]);
        Ok(again)
    }

    /// Ask the firmware to trust the key this computer signs its own drivers with. True when a request was made.
    fn enroll_key(&self) -> Result<bool> {
        let keys = ["/var/lib/shim-signed/mok/MOK.der", "/var/lib/dkms/mok.pub"];
        let Some(key) = keys.iter().find(|k| Path::new(k).exists()) else {
            return Err(t("the key that signs the driver was not found").into());
        };
        let state = output("mokutil", &["--test-key", key]);
        if state.contains("already enrolled") {
            return Ok(false);
        }
        if state.contains("enrollment request") {
            self.sh(&["mokutil", "--revoke-import"])?; // start over, with the password shown in the window
        }
        let hash = "/run/razerhub-mok-hash";
        let text = output("mokutil", &[&format!("--generate-hash={MOK_PASSWORD}")]);
        self.write(hash, &text)?;
        let done = self.sh(&["mokutil", "--import", key, "--hash-file", hash]);
        let _ = fs::remove_file(hash);
        done.map(|_| true)
    }

    fn uninstall(&self) -> Result {
        for path in [LAUNCHER, "/usr/share/applications/razerhub.desktop", "/etc/udev/rules.d/70-razerhub.rules",
            "/usr/share/kglobalaccel/razerhub-shortcuts.desktop", "/usr/share/icons/hicolor/scalable/apps/razerhub.svg"] {
            self.sh(&["rm", "-f", path])?;
        }
        for size in [16, 22, 24, 32, 48, 64, 128, 256, 512] {
            self.sh(&["rm", "-f", &format!("/usr/share/icons/hicolor/{size}x{size}/apps/razerhub.png")])?;
        }
        self.sh(&["rm", "-rf", PREFIX])?;
        self.try_sh(&["udevadm", "control", "--reload"]);
        Ok(())
    }
}

/// The person who asked, not root: pkexec and sudo both say who it was.
fn asking_user() -> Option<String> {
    let uid = std::env::var("PKEXEC_UID").or_else(|_| std::env::var("SUDO_UID")).ok()?;
    let uid: u32 = uid.parse().ok()?;
    let entry = output("getent", &["passwd", &uid.to_string()]);
    let name = entry.split(':').next()?.to_string();
    (uid != 0 && !name.is_empty()).then_some(name)
}

pub fn main(args: &[String]) -> i32 {
    let has_flag = |f: &str| args.iter().any(|a| a == f);
    lang::set(args.iter().skip_while(|a| *a != "--language").nth(1).map_or("en", String::as_str));
    let root = Root { system: System::probe(), dry: has_flag("--dry-run") };
    if !root.dry && output("id", &["-u"]) != "0" {
        eprintln!("This part needs administrator rights.");
        return 1;
    }
    let fail = |e: String| {
        say("failed", &e);
        1
    };
    if args.first().map(String::as_str) == Some("uninstall") {
        say("step", "remove");
        return match root.uninstall() {
            Ok(()) => { say("done", ""); 0 }
            Err(e) => fail(e),
        };
    }
    if let Some(reason) = root.system.blocker() {
        return fail(reason.into());
    }
    let Some(user) = asking_user() else { return fail(t("could not tell which user is installing").into()) };
    let openrazer = has_flag("--openrazer");

    say("step", "dependencies");
    if let Err(e) = root.dependencies() {
        return fail(e);
    }
    if openrazer {
        say("step", "openrazer");
        // The webcam and headsets work without it, so go on and say what happened.
        let result = root.openrazer();
        if !root.dry && system::openrazer_installed() {
            // Package managers also report an error when only the driver could not be built.
            let release = output("uname", &["-r"]);
            if !ok("modinfo", &["-k", &release, "razermouse"]) {
                say("warning", &tf("OpenRazer is installed, but its driver could not be built for the kernel in use ({release}). \
                                     Update your system, restart, and run this installer again.", &[("release", &release)]));
            }
        } else if let Err(e) = result {
            say("warning", &tf("OpenRazer could not be installed. {reason}", &[("reason", &e)]));
        }
    }
    say("step", "application");
    if let Err(e) = root.application() {
        return fail(e);
    }
    say("step", "access");
    match root.access(&user, openrazer || root.system.openrazer) {
        Ok(true) => say("needs", "login"),
        Ok(false) => {}
        Err(e) => say("warning", &e),
    }
    if system::openrazer_installed() {
        let mut restart = openrazer;
        // Also when OpenRazer was already there: the blue screen may have been missed the last time.
        if root.system.enroll_key() {
            match root.enroll_key() {
                Ok(true) => {
                    say("needs", "blue-screen");
                    restart = true;
                }
                Ok(false) => {}
                Err(e) => say("warning", &tf("Secure Boot could not be prepared: {reason}", &[("reason", &e)])),
            }
        }
        if restart {
            say("needs", "restart");
        }
    }
    say("done", "");
    0
}
