"""Secure Boot / anti-cheat assistant.

OpenRazer's kernel driver (and NVIDIA's) is built on the user's machine, so with
Secure Boot it has to be signed with a key the user generated and enrolled as a
Machine Owner Key (MOK). Easy Anti-Cheat for Linux v2 (Fortnite) refuses to start
while *any* enrolled MOK is not a well-known distribution key, so that setup locks
the game out.

Universal Blue publishes the same modules prebuilt for Fedora's stock kernels and
signed with its own key, which is on the anti-cheat's list. This package swaps the
locally built modules for those, enrolls that key and removes the local ones:

  system    read-only inspection of the machine (keys, modules, requirements)
  modsig    cryptographic check of a kernel module's signature
  registry  download of the signed modules from ghcr.io
  flow      what the next step is, and the state kept across reboots
  helper    the few operations that need root (run through pkexec)

Fedora with its stock kernel only. See docs/secure-boot-anticheat.md.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"

# Universal Blue's kernel module signing certificate ("ublue kernel"), copied from
# https://github.com/ublue-os/akmods (certs/public_key.der). Every module installed by this
# package must carry a valid signature from it.
UBLUE_CERT = DATA / "ublue-kernel-signing.der"
UBLUE_CERT_SHA256 = "4e5c68474cb133fd8984d9599762cece9100c3e6cd8a9709aeaabd85dd9e70d1"
UBLUE_CERT_SHA1 = "2b:e9:91:e3:b1:b5:40:70:f4:3d:80:bb:13:eb:c6:57:e5:a3:78:0d"
UBLUE_SIGNER = "ublue kernel"

# One-time password typed at the firmware's blue "MOK management" screen. That screen uses the
# US keyboard layout, so it is digits only: they sit on the same keys in every layout.
MOK_PASSWORD = "12345678"


def ublue_cert() -> bytes:
    """The bundled certificate, refusing to return anything but the pinned file."""
    data = UBLUE_CERT.read_bytes()
    if hashlib.sha256(data).hexdigest() != UBLUE_CERT_SHA256:
        raise RuntimeError(f"{UBLUE_CERT} is not the Universal Blue certificate this version was built for")
    return data
