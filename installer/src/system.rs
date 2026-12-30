//! What computer this is and which Razer devices are plugged into it. Only reads.
use crate::lang::t;
use std::{collections::BTreeMap, fs, path::Path, process::Command};

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Family {
    Fedora,
    Ubuntu,
    Debian,
    Arch,
    Suse,
    Unknown,
}

#[derive(Clone, Debug)]
pub struct Razer {
    pub name: String,
    pub kind: String,
}

#[derive(Clone, Debug)]
pub struct System {
    pub family: Family,
    pub id: String,
    pub version_id: String,
    pub pretty: String,
    pub immutable: bool,
    pub secure_boot: bool,
    pub devices: Vec<Razer>,
    pub openrazer: bool,
    pub installed: Option<String>,
}

pub fn read(path: impl AsRef<Path>) -> String {
    fs::read_to_string(path).unwrap_or_default().trim().to_string()
}

pub fn has(program: &str) -> bool {
    std::env::var("PATH").unwrap_or_default().split(':').chain(["/usr/sbin", "/sbin"])
        .any(|d| Path::new(d).join(program).is_file())
}

pub fn output(program: &str, args: &[&str]) -> String {
    Command::new(program).args(args).env("LC_ALL", "C").output()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default()
}

pub fn ok(program: &str, args: &[&str]) -> bool {
    Command::new(program).args(args).output().is_ok_and(|o| o.status.success())
}

fn os_release(text: &str) -> BTreeMap<String, String> {
    text.lines().filter_map(|l| l.split_once('='))
        .map(|(k, v)| (k.to_string(), v.trim_matches(['"', '\'']).to_string())).collect()
}

pub fn family(os: &BTreeMap<String, String>) -> Family {
    let get = |k: &str| os.get(k).map(String::as_str).unwrap_or("");
    let ids: Vec<&str> = [get("ID")].into_iter().chain(get("ID_LIKE").split_whitespace()).collect();
    // Mint and others exist in an Ubuntu and a Debian edition; only the first names its Ubuntu release.
    if ids[0] == "ubuntu" || !get("UBUNTU_CODENAME").is_empty() {
        return Family::Ubuntu;
    }
    for id in ids {
        match id {
            "fedora" => return Family::Fedora,
            "debian" => return Family::Debian,
            "arch" | "archlinux" => return Family::Arch,
            "suse" | "opensuse" | "opensuse-tumbleweed" | "opensuse-leap" | "opensuse-slowroll" => return Family::Suse,
            _ => {}
        }
    }
    Family::Unknown
}

/// Product id -> (kind, name) of what OpenRazer drives; the same list the application uses.
fn catalog() -> serde_json::Value {
    serde_json::from_str(include_str!("../../razerhub/data/catalog.json")).unwrap()
}

/// From the USB interfaces: (class, protocol) in hexadecimal.
pub fn kind_of(interfaces: &[(String, String)]) -> &'static str {
    let any = |c: &str, p: &str| interfaces.iter().any(|(ic, ip)| ic == c && (p.is_empty() || ip == p));
    if any("0e", "") {
        "webcam"
    } else if any("01", "") {
        "headset"
    } else if any("03", "02") {
        "mouse"
    } else if any("03", "01") {
        "keyboard"
    } else {
        "accessory"
    }
}

/// A wireless headset is a second USB device while its cable is in: (product, its dongle). See razerhub/catalog.py.
const ON_CABLE: [(&str, &str); 1] = [("0573", "0574")];

pub fn devices(root: &Path) -> Vec<Razer> {
    let catalog = catalog();
    let mut found: Vec<Razer> = Vec::new();
    let Ok(entries) = fs::read_dir(root) else { return found };
    let mut paths: Vec<_> = entries.flatten().map(|e| e.path()).collect();
    paths.sort();
    paths.retain(|d| read(d.join("idVendor")) == "1532");
    let products: Vec<_> = paths.iter().map(|d| read(d.join("idProduct"))).collect();
    for (dir, product) in paths.iter().zip(&products) {
        if ON_CABLE.iter().any(|(cable, dongle)| product == cable && products.iter().any(|p| p == dongle)) {
            continue;
        }
        let port = dir.file_name().unwrap().to_string_lossy().to_string();
        let known = &catalog[product];
        let interfaces: Vec<_> = fs::read_dir(dir).into_iter().flatten().flatten().map(|e| e.path())
            .filter(|p| p.file_name().unwrap().to_string_lossy().starts_with(&format!("{port}:")))
            .map(|p| (read(p.join("bInterfaceClass")), read(p.join("bInterfaceProtocol")))).collect();
        let usb_name = read(dir.join("product"));
        let name = known[1].as_str().map(str::to_string)
            .unwrap_or(if usb_name.is_empty() { "Razer device".into() } else { usb_name });
        let name = name.split(" (").next().unwrap().to_string(); // "(Wired)" and "(Wireless)" are one mouse
        let name = if name.starts_with("Razer") { name } else { format!("Razer {name}") };
        if !found.iter().any(|d| d.name == name) {
            let kind = known[0].as_str().unwrap_or_else(|| kind_of(&interfaces)).to_string();
            found.push(Razer { kind, name });
        }
    }
    found
}

pub fn secure_boot() -> bool {
    fs::read_dir("/sys/firmware/efi/efivars").into_iter().flatten().flatten()
        .find(|e| e.file_name().to_string_lossy().starts_with("SecureBoot-"))
        .and_then(|e| fs::read(e.path()).ok()).is_some_and(|b| b.last() == Some(&1))
}

pub fn openrazer_installed() -> bool {
    ok("python3", &["-c", "import openrazer.client, openrazer_daemon"])
}

impl System {
    pub fn probe() -> Self {
        let os = os_release(&fs::read_to_string("/etc/os-release").unwrap_or_default());
        let get = |k: &str| os.get(k).cloned().unwrap_or_default();
        System {
            family: family(&os),
            id: get("ID"),
            version_id: get("VERSION_ID"),
            pretty: get("PRETTY_NAME"),
            immutable: Path::new("/run/ostree-booted").exists() || has("transactional-update") || get("ID") == "steamos",
            secure_boot: secure_boot(),
            devices: devices(Path::new("/sys/bus/usb/devices")),
            openrazer: openrazer_installed(),
            installed: Path::new("/opt/razerhub/razerhub").is_dir().then(|| {
                let v = read("/opt/razerhub/VERSION");
                if v.is_empty() { "an earlier version".into() } else { v }
            }),
        }
    }

    /// Why RazerHub cannot be installed here, if so.
    pub fn blocker(&self) -> Option<&'static str> {
        if self.immutable {
            Some(t("This system keeps its own files read-only, and RazerHub's installer does not support that yet."))
        } else if self.family == Family::Unknown {
            Some(t("The installer knows Fedora, Ubuntu, Debian, Arch, openSUSE and the distributions based on them. \
                    This one is not among them."))
        } else {
            None
        }
    }

    /// Whether a locally built driver needs its key confirmed by the user in the firmware.
    pub fn enroll_key(&self) -> bool {
        self.secure_boot && matches!(self.family, Family::Ubuntu | Family::Debian | Family::Suse)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fam(text: &str) -> Family {
        family(&os_release(text))
    }

    #[test]
    fn families() {
        assert_eq!(fam("ID=fedora"), Family::Fedora);
        assert_eq!(fam("ID=nobara\nID_LIKE=\"rhel centos fedora\""), Family::Fedora);
        assert_eq!(fam("ID=ubuntu\nID_LIKE=debian\nUBUNTU_CODENAME=noble"), Family::Ubuntu);
        assert_eq!(fam("ID=linuxmint\nID_LIKE=\"ubuntu debian\"\nUBUNTU_CODENAME=noble"), Family::Ubuntu);
        assert_eq!(fam("ID=linuxmint\nID_LIKE=debian\nDEBIAN_CODENAME=trixie"), Family::Debian);
        assert_eq!(fam("ID=cachyos\nID_LIKE=arch"), Family::Arch);
        assert_eq!(fam("ID=\"opensuse-tumbleweed\"\nID_LIKE=\"opensuse suse\""), Family::Suse);
        assert_eq!(fam("ID=void"), Family::Unknown);
    }

    #[test]
    fn plugged_in_devices() {
        let root = std::env::temp_dir().join(format!("razerhub-usb-{}", std::process::id()));
        let add = |port: &str, vid: &str, pid: &str, name: &str, class: &str| {
            let d = root.join(port);
            fs::create_dir_all(d.join(format!("{port}:1.0"))).unwrap();
            fs::write(d.join("idVendor"), vid).unwrap();
            fs::write(d.join("idProduct"), pid).unwrap();
            fs::write(d.join("product"), name).unwrap();
            fs::write(d.join(format!("{port}:1.0")).join("bInterfaceClass"), class).unwrap();
        };
        add("1-1", "1532", "00ab", "Razer Basilisk V3 Pro", "03");
        add("1-2", "1532", "00aa", "Razer Basilisk V3 Pro", "03");
        add("1-3", "1532", "0e0b", "Razer Kiyo V2", "0e");
        add("1-5", "1532", "0574", "Razer Barracuda X Chroma", "01");
        add("1-6", "1532", "0573", "Barracuda X Chroma USB", "03");
        add("1-4", "046d", "c332", "Something else", "03");
        let found = devices(&root);
        fs::remove_dir_all(&root).unwrap();
        assert_eq!(found.len(), 3, "{found:?}");
        assert_eq!(found[0].kind, "mouse");
        assert_eq!(found[1].kind, "webcam");
    }
}
