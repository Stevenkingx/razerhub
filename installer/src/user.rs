//! The part that runs as the user: start at login, desktop icon, OpenRazer's daemon, opening the application.
use crate::system::{has, output};
use std::{fs, os::unix::fs::PermissionsExt, path::PathBuf, process::{Command, Stdio}};

const PACKAGING: &str = "/opt/razerhub/packaging";
const EXTENSION: &str = "razerhub-osd@ochoalabs";

fn home() -> PathBuf {
    PathBuf::from(std::env::var("HOME").unwrap_or_default())
}

fn config() -> PathBuf {
    std::env::var("XDG_CONFIG_HOME").map(PathBuf::from).unwrap_or_else(|_| home().join(".config"))
}

fn autostart() -> PathBuf {
    config().join("autostart/razerhub.desktop")
}

fn desktop_icon() -> Option<PathBuf> {
    let dir = PathBuf::from(output("xdg-user-dir", &["DESKTOP"]));
    (dir.is_dir() && dir != home()).then(|| dir.join("razerhub.desktop"))
}

fn extension() -> PathBuf {
    home().join(".local/share/gnome-shell/extensions").join(EXTENSION)
}

/// Processes of the application itself, to be replaced by the new version.
fn stop_running() {
    for pid in output("pgrep", &["-u", &output("id", &["-u"]), "-f", "^[^ ]*python3[^ ]* -m razerhub"]).lines() {
        let _ = Command::new("kill").arg(pid).status();
    }
}

pub fn start(args: &[&str]) {
    let _ = Command::new("setsid").arg("/usr/local/bin/razerhub").args(args)
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn();
}

pub fn finish(at_login: bool, icon: bool, openrazer: bool) -> Result<(), String> {
    let e = |e: std::io::Error| e.to_string();
    stop_running();
    if at_login {
        fs::create_dir_all(autostart().parent().unwrap()).map_err(e)?;
        fs::copy(format!("{PACKAGING}/razerhub-autostart.desktop"), autostart()).map_err(e)?;
    } else {
        let _ = fs::remove_file(autostart());
    }
    if let (true, Some(path)) = (icon, desktop_icon()) {
        fs::copy(format!("{PACKAGING}/razerhub.desktop"), &path).map_err(e)?;
        fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).map_err(e)?;
        let _ = Command::new("gio").args(["set", &path.to_string_lossy(), "metadata::trusted", "true"]).output();
    }
    if openrazer {
        let _ = Command::new("systemctl").args(["--user", "daemon-reload"]).output();
        let _ = Command::new("systemctl").args(["--user", "enable", "--now", "openrazer-daemon.service"]).output();
    }
    if has("gnome-extensions") {
        fs::create_dir_all(extension()).map_err(e)?;
        for f in fs::read_dir(format!("{PACKAGING}/gnome-extension/{EXTENSION}")).into_iter().flatten().flatten() {
            fs::copy(f.path(), extension().join(f.file_name())).map_err(e)?;
        }
        let _ = Command::new("gnome-extensions").args(["enable", EXTENSION]).output();
    }
    Ok(())
}

/// What was chosen in the settings of a RazerHub that is already here.
pub fn saved_language() -> Option<String> {
    let state: serde_json::Value = serde_json::from_slice(&fs::read(config().join("razerhub/state.json")).ok()?).ok()?;
    state["settings"]["language"].as_str().filter(|c| !c.is_empty()).map(String::from)
}

/// The application speaks what was chosen in the installer; it follows the system when that is the system's language.
pub fn language(code: &str) {
    let system = crate::lang::of_system(|v| std::env::var(v).ok());
    let code = if code == system { "system" } else { code };
    let _ = Command::new("/usr/local/bin/razerhub").args(["language", code]).output();
}

/// Profiles in ~/.config/razerhub stay.
pub fn remove() {
    stop_running();
    let _ = fs::remove_file(autostart());
    if let Some(icon) = desktop_icon() {
        let _ = fs::remove_file(icon);
    }
    let _ = fs::remove_dir_all(extension());
}

pub fn restart_computer() {
    let _ = Command::new("systemctl").arg("reboot").spawn();
}
