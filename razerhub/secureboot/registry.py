"""Download Universal Blue's signed kernel modules from ghcr.io.

Universal Blue publishes one container image per Fedora kernel
(ghcr.io/ublue-os/akmods:main-<fedora>-<kernel>) holding RPMs with the prebuilt
modules. Only the module files are wanted, so the image layer is streamed and
the one RPM picked out of it on the fly; nothing else is kept. The modules are
not trusted because of where they came from: each one must carry a valid
Universal Blue signature before it is stored (see modsig).

Runs as the normal user. Only stdlib, so the root helper can import it too.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..i18n import tr
from . import modsig, ublue_cert
from .system import KMODS, arch_tag, module_field

REGISTRY = "https://ghcr.io"
ORG = "ublue-os"
USER_AGENT = "razerhub-secureboot"
MANIFEST_TYPES = ", ".join((
    "application/vnd.oci.image.manifest.v1+json", "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json", "application/vnd.docker.distribution.manifest.list.v2+json"))
OCI_ARCH = {"x86_64": "amd64", "aarch64": "arm64"}
MAX_RPM = 512 << 20

Progress = Callable[[str, int, int], None]   # (what, bytes done, bytes total)


class RegistryError(Exception):
    pass


def cache_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "razerhub" / "secureboot"


class Image:
    """One repository on ghcr.io, read anonymously."""

    def __init__(self, name: str):
        self.repo = f"{ORG}/{name}"
        self._token = ""

    def _open(self, path: str, accept: str = ""):
        if not self._token:
            q = urllib.parse.urlencode({"service": "ghcr.io", "scope": f"repository:{self.repo}:pull"})
            with self._get(f"{REGISTRY}/token?{q}") as r:
                self._token = json.load(r)["token"]
        return self._get(f"{REGISTRY}/v2/{self.repo}/{path}", accept, self._token)

    @staticmethod
    def _get(url: str, accept: str = "", token: str = ""):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        if accept:
            req.add_header("Accept", accept)
        if token:
            # Blobs redirect to a CDN that must not receive the registry token.
            req.add_unredirected_header("Authorization", f"Bearer {token}")
        return urllib.request.urlopen(req, timeout=30)

    def manifest(self, tag: str) -> dict | None:
        """The single-platform manifest behind a tag, None when the tag does not exist."""
        try:
            with self._open(f"manifests/{tag}", MANIFEST_TYPES) as r:
                m = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise RegistryError(f"ghcr.io answered {e.code} for {self.repo}:{tag}") from e
        except (OSError, ValueError, KeyError) as e:
            raise RegistryError(tr("could not reach ghcr.io ({reason})", reason=e)) from e
        if "manifests" in m:   # multi-arch index
            want = OCI_ARCH.get(arch_tag(), arch_tag())
            digest = next((x["digest"] for x in m["manifests"]
                           if x.get("platform", {}).get("architecture") == want), None)
            return self.manifest(digest) if digest else None
        return m

    def labels(self, manifest: dict) -> dict:
        try:
            with self._open(f"blobs/{manifest['config']['digest']}") as r:
                return json.load(r).get("config", {}).get("Labels") or {}
        except (OSError, ValueError, KeyError) as e:
            raise RegistryError(f"could not read the image description ({e})") from e

    def fetch_rpm(self, manifest: dict, rpm_name: str, dest: Path, progress: Progress) -> Path:
        """Stream the image and keep rpms/kmods/<rpm_name>-*.rpm. The layer digest is checked."""
        layers = manifest.get("layers", [])
        total = sum(layer.get("size", 0) for layer in layers)
        done = 0
        found: Path | None = None
        dest.mkdir(parents=True, exist_ok=True)
        for layer in layers:
            mode = {"gzip": "r|gz", "zstd": "r|zst"}.get(layer["mediaType"].rsplit("+", 1)[-1])
            if mode is None:
                raise RegistryError(f"unsupported image layer type {layer['mediaType']}")
            try:
                with self._open(f"blobs/{layer['digest']}") as resp:
                    reader = _HashingReader(resp, lambda n, base=done: progress(self.repo, base + n, total))
                    with tarfile.open(fileobj=reader, mode=mode) as tar:
                        for member in tar:
                            name = member.name.lstrip("./")
                            base = os.path.basename(name)
                            if (found is None and member.isreg() and name.startswith("rpms/kmods/")
                                    and base.startswith(rpm_name + "-") and base.endswith(".rpm")
                                    and member.size <= MAX_RPM):
                                found = dest / base
                                with open(found, "wb") as out:
                                    shutil.copyfileobj(tar.extractfile(member), out)
                    while reader.read(1 << 20):
                        pass
            except RegistryError:
                raise
            except (OSError, tarfile.TarError, EOFError) as e:
                raise RegistryError(tr("download of {name} failed ({reason})", name=self.repo, reason=e)) from e
            if "sha256:" + reader.sha256.hexdigest() != layer["digest"]:
                if found:
                    found.unlink(missing_ok=True)
                raise RegistryError(tr("{name}: the download does not match its checksum", name=self.repo))
            done += layer.get("size", 0)
        if found is None:
            raise RegistryError(f"{self.repo} does not contain {rpm_name}")
        return found


class _HashingReader:
    """File-like wrapper that hashes and counts what tarfile reads from the network."""

    def __init__(self, raw, on_bytes: Callable[[int], None]):
        self.raw, self.on_bytes = raw, on_bytes
        self.sha256 = hashlib.sha256()
        self.count = 0

    def read(self, n: int = -1) -> bytes:
        data = self.raw.read(n)
        if data:
            self.sha256.update(data)
            self.count += len(data)
            self.on_bytes(self.count)
        return data


# --- what is published ------------------------------------------------------------------

def kernel_tag(fedora: str, kernel: str) -> str:
    return f"main-{fedora}-{kernel}"          # `uname -r` already ends in the architecture


def latest_tag(fedora: str) -> str:
    return f"main-{fedora}-{arch_tag()}"


@dataclass
class Offer:
    """What Universal Blue publishes for one kernel."""
    kernel: str
    manifests: dict[str, dict] = field(default_factory=dict)    # set id -> manifest
    versions: dict[str, str] = field(default_factory=dict)      # set id -> module version, when the image tells


def _nvidia_version(labels: dict) -> str:
    try:
        evr = json.loads(labels.get("io.github.ublue-os.akmods.fingerprint-inputs", "{}")).get("nvidia_akmod_evr", "")
    except ValueError:
        return ""
    return evr.split(":")[-1].split("-")[0]


def offer_for(fedora: str, kernel: str, sets: list[str]) -> Offer | None:
    """Signed modules for exactly this kernel, None unless every requested set is published."""
    offer = Offer(kernel)
    for sid in sets:
        image = Image(KMODS[sid]["image"])
        manifest = image.manifest(kernel_tag(fedora, kernel))
        if manifest is None:
            return None
        offer.manifests[sid] = manifest
        if sid == "nvidia":
            offer.versions[sid] = _nvidia_version(image.labels(manifest))
    return offer


def latest_kernel(fedora: str, sets: list[str]) -> str | None:
    """The newest kernel every requested set is currently built for."""
    kernels = set()
    for sid in sets:
        image = Image(KMODS[sid]["image"])
        manifest = image.manifest(latest_tag(fedora))
        if manifest is None:
            return None
        kernels.add(image.labels(manifest).get("ostree.linux", ""))
    return kernels.pop() if len(kernels) == 1 and "" not in kernels else None


# --- module files out of an RPM ---------------------------------------------------------

def rpm_modules(rpm: Path) -> dict[str, bytes]:
    """{file name: contents} of every kernel module in an RPM, without unpacking it to disk."""
    try:
        cpio = subprocess.run(["rpm2cpio", str(rpm)], capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise RegistryError(f"could not read {rpm.name} ({e})") from e
    return cpio_modules(cpio)


def cpio_modules(cpio: bytes) -> dict[str, bytes]:
    """Kernel modules in a "newc" cpio stream (what rpm2cpio emits): 110-byte ASCII header,
    name, data, each padded to 4 bytes. Only regular files under lib/modules/ are taken, by
    base name, so nothing in the archive can choose where it is written."""
    out, pos = {}, 0
    while pos + 110 <= len(cpio):
        if cpio[pos:pos + 6] != b"070701":
            raise RegistryError("unexpected package format")
        fields = [int(cpio[pos + 6 + i * 8:pos + 14 + i * 8], 16) for i in range(13)]
        mode, size, namesize = fields[1], fields[6], fields[11]
        name_start = pos + 110
        name = cpio[name_start:name_start + namesize - 1].decode(errors="replace")
        data_start = (name_start + namesize + 3) & ~3
        if name == "TRAILER!!!":
            break
        base = os.path.basename(name)
        if mode & 0o170000 == 0o100000 and ".ko" in base and "/lib/modules/" in "/" + name.lstrip("./"):
            out[base] = cpio[data_start:data_start + size]
        pos = (data_start + size + 3) & ~3
    return out


# --- download ---------------------------------------------------------------------------

@dataclass
class Bundle:
    """Verified module files for one kernel, ready for the root helper."""
    kernel: str
    path: Path
    sets: dict[str, dict] = field(default_factory=dict)    # set id -> {"version": str, "modules": [file names]}

    def save(self) -> None:
        (self.path / "bundle.json").write_text(json.dumps({"kernel": self.kernel, "sets": self.sets}, indent=2))

    @classmethod
    def load(cls, path: Path) -> "Bundle | None":
        try:
            data = json.loads((path / "bundle.json").read_text())
            return cls(data["kernel"], path, data["sets"])
        except (OSError, ValueError, KeyError):
            return None


def verify_set(directory: Path, kernel: str, names: list[str], cert: bytes) -> str:
    """Check every module of a set (signature, built for this kernel); returns their version."""
    version = ""
    if not names:
        raise RegistryError("no kernel modules found")
    for name in names:
        path = directory / name
        try:
            modsig.verify(path, cert)
        except (modsig.SignatureError, OSError, EOFError, ValueError) as e:
            raise RegistryError(f"{name} is not signed by Universal Blue ({e})") from e
        vermagic = module_field(path, "vermagic").split(" ")[0]
        if vermagic != kernel:
            raise RegistryError(f"{name} was built for kernel {vermagic or '?'}, not {kernel}")
        version = version or module_field(path, "version")
    return version


def download(offer: Offer, progress: Progress = lambda *_: None) -> Bundle:
    """Fetch, unpack and verify the modules of an offer into the cache."""
    cert = ublue_cert()
    path = cache_dir() / offer.kernel
    bundle = Bundle(offer.kernel, path)
    for sid, manifest in offer.manifests.items():
        target = path / sid
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True)
        rpm = Image(KMODS[sid]["image"]).fetch_rpm(manifest, KMODS[sid]["rpm"], path / "rpm", progress)
        try:
            modules = rpm_modules(rpm)
            for name, data in modules.items():
                (target / name).write_bytes(data)
            version = verify_set(target, offer.kernel, sorted(modules), cert)
        except RegistryError:
            shutil.rmtree(target, ignore_errors=True)
            raise
        finally:
            rpm.unlink(missing_ok=True)
        bundle.sets[sid] = {"version": version, "modules": sorted(modules)}
    shutil.rmtree(path / "rpm", ignore_errors=True)
    bundle.save()
    return bundle


def cached(kernel: str, sets: list[str]) -> Bundle | None:
    """A previously downloaded bundle that still covers these sets and still verifies."""
    path = cache_dir() / kernel
    bundle = Bundle.load(path)
    if bundle is None or bundle.kernel != kernel or any(s not in bundle.sets for s in sets):
        return None
    try:
        cert = ublue_cert()
        for sid in sets:
            verify_set(path / sid, kernel, bundle.sets[sid]["modules"], cert)
    except RegistryError:
        return None
    return bundle
