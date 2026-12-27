//! Packs the application into the installer, so that it is one file to hand out. With it goes OpenRazer: its Python
//! part and its source as they are, and its driver compiled as a library (see native/).
use std::{env, fs::File, path::Path, process::Command};

fn main() {
    let root = Path::new(&env::var("CARGO_MANIFEST_DIR").unwrap()).parent().unwrap().to_path_buf();
    let out = Path::new(&env::var("OUT_DIR").unwrap()).join("payload.tar.gz");
    let gz = flate2::write::GzEncoder::new(File::create(out).unwrap(), flate2::Compression::best());
    let mut tar = tar::Builder::new(gz);
    tar.mode(tar::HeaderMode::Deterministic);
    for dir in ["razerhub", "packaging"] {
        println!("cargo:rerun-if-changed={}", root.join(dir).display());
        add(&mut tar, &root, Path::new(dir), Path::new(dir));
    }
    for dir in ["third_party", "native"] {
        println!("cargo:rerun-if-changed={}", root.join(dir).display());
    }
    add(&mut tar, &root, Path::new("third_party/openrazer"), Path::new("vendor/openrazer"));
    let arch = env::var("CARGO_CFG_TARGET_ARCH").unwrap();
    tar.append_path_with_name(driver(&root), format!("vendor/librazer-{arch}.so")).unwrap();
    tar.into_inner().unwrap().finish().unwrap();
    let version = std::fs::read_to_string(root.join("pyproject.toml")).unwrap();
    let version = version.lines().find_map(|l| l.strip_prefix("version = ")).unwrap().trim_matches('"').to_string();
    println!("cargo:rerun-if-changed={}", root.join("pyproject.toml").display());
    println!("cargo:rustc-env=RAZERHUB_VERSION={version}");
}

/// native/Makefile does the same, for running RazerHub from its source.
fn driver(root: &Path) -> std::path::PathBuf {
    let library = Path::new(&env::var("OUT_DIR").unwrap()).join("librazer.so");
    let source = root.join("third_party/openrazer/driver");
    let files = ["razermouse_driver", "razerkbd_driver", "razeraccessory_driver", "razerkraken_driver", "razercommon", "razerchromacommon"]
        .map(|f| source.join(format!("{f}.c")));
    let done = Command::new(env::var("CC").unwrap_or("cc".into()))
        .args(["-std=gnu11", "-O2", "-s", "-fPIC", "-w", "-shared", "-Wl,--no-undefined", "-I"]).arg(root.join("native"))
        .args(files).arg(root.join("native/host.c")).arg("-lpthread").arg("-o").arg(&library)
        .status().expect("a C compiler is needed");
    assert!(done.success(), "OpenRazer's driver did not compile");
    library
}

fn add<W: std::io::Write>(tar: &mut tar::Builder<W>, root: &Path, rel: &Path, to: &Path) {
    let mut entries: Vec<_> = std::fs::read_dir(root.join(rel)).unwrap().map(|e| e.unwrap().path()).collect();
    entries.sort();
    for path in entries {
        let name = path.file_name().unwrap().to_str().unwrap();
        if name == "__pycache__" || name.ends_with(".pyc") {
            continue;
        }
        let (rel, to) = (rel.join(name), to.join(name));
        if path.is_dir() {
            add(tar, root, &rel, &to);
        } else {
            tar.append_path_with_name(&path, to).unwrap();
        }
    }
}
