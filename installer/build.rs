//! Packs the application into the installer, so that it is one file to hand out.
use std::{env, fs::File, path::Path};

fn main() {
    let root = Path::new(&env::var("CARGO_MANIFEST_DIR").unwrap()).parent().unwrap().to_path_buf();
    let out = Path::new(&env::var("OUT_DIR").unwrap()).join("payload.tar.gz");
    let gz = flate2::write::GzEncoder::new(File::create(out).unwrap(), flate2::Compression::best());
    let mut tar = tar::Builder::new(gz);
    tar.mode(tar::HeaderMode::Deterministic);
    for dir in ["razerhub", "packaging"] {
        println!("cargo:rerun-if-changed={}", root.join(dir).display());
        add(&mut tar, &root, Path::new(dir));
    }
    tar.into_inner().unwrap().finish().unwrap();
    let version = std::fs::read_to_string(root.join("pyproject.toml")).unwrap();
    let version = version.lines().find_map(|l| l.strip_prefix("version = ")).unwrap().trim_matches('"').to_string();
    println!("cargo:rerun-if-changed={}", root.join("pyproject.toml").display());
    println!("cargo:rustc-env=RAZERHUB_VERSION={version}");
}

fn add<W: std::io::Write>(tar: &mut tar::Builder<W>, root: &Path, rel: &Path) {
    let mut entries: Vec<_> = std::fs::read_dir(root.join(rel)).unwrap().map(|e| e.unwrap().path()).collect();
    entries.sort();
    for path in entries {
        let name = path.file_name().unwrap().to_str().unwrap();
        if name == "__pycache__" || name.ends_with(".pyc") {
            continue;
        }
        let rel = path.strip_prefix(root).unwrap();
        if path.is_dir() {
            add(tar, root, rel);
        } else {
            tar.append_path_with_name(&path, rel).unwrap();
        }
    }
}
