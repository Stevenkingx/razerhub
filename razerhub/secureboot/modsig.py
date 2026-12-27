"""Verify a kernel module's appended signature against a certificate.

`modinfo -F signer` only prints the name stored next to the signature; anybody can
write "ublue kernel" there. This does what the kernel will do at load time: check
the PKCS#7 signature over the module's contents, so a module that passes here is
one the kernel accepts once the certificate is enrolled.

Layout of a signed module (include/linux/module_signature.h):

    <module> <PKCS#7 signature, DER> <struct module_signature> "~Module signature appended~\\n"
"""
from __future__ import annotations

import gzip
import lzma
import ssl
import struct
import subprocess
import tempfile
from pathlib import Path

MAGIC = b"~Module signature appended~\n"
PKEY_ID_PKCS7 = 2
# u8 algo, hash, id_type, signer_len, key_id_len, pad[3]; __be32 sig_len
_TRAILER = struct.Struct(">BBBBB3xI")


class SignatureError(Exception):
    pass


def read_module(path: Path) -> bytes:
    """The uncompressed module (.ko, .ko.xz, .ko.gz or .ko.zst)."""
    raw = Path(path).read_bytes()
    name = str(path)
    try:
        if name.endswith(".xz"):
            return lzma.decompress(raw)
        if name.endswith(".gz"):
            return gzip.decompress(raw)
        if name.endswith(".zst"):
            try:
                from compression import zstd  # Python 3.14+
            except ImportError as e:
                raise SignatureError("zstd-compressed modules need Python 3.14 or newer") from e
            return zstd.decompress(raw)
    except SignatureError:
        raise
    except Exception as e:   # lzma.LZMAError, zlib.error, EOFError...: a damaged file
        raise SignatureError(f"{Path(path).name}: damaged file") from e
    return raw


def split(module: bytes) -> tuple[bytes, bytes]:
    """(signed content, PKCS#7 signature) of an uncompressed module."""
    if not module.endswith(MAGIC):
        raise SignatureError("module is not signed")
    end = len(module) - len(MAGIC)
    if end < _TRAILER.size:
        raise SignatureError("truncated signature")
    _algo, _hash, id_type, signer_len, key_id_len, sig_len = _TRAILER.unpack_from(module, end - _TRAILER.size)
    if id_type != PKEY_ID_PKCS7 or signer_len or key_id_len:
        raise SignatureError("unsupported signature type")
    sig_end = end - _TRAILER.size
    if not 0 < sig_len <= sig_end:
        raise SignatureError("corrupt signature length")
    return module[:sig_end - sig_len], module[sig_end - sig_len:sig_end]


def verify(path: Path, cert_der: bytes) -> None:
    """Raise SignatureError unless `path` carries a valid signature made with `cert_der`."""
    content, signature = split(read_module(path))
    with tempfile.TemporaryDirectory(prefix="razerhub-modsig-") as tmp:
        t = Path(tmp)
        (t / "content").write_bytes(content)
        (t / "sig.p7s").write_bytes(signature)
        (t / "cert.pem").write_text(ssl.DER_cert_to_PEM_cert(cert_der))
        # -nointern: the signer must be the certificate given here, not one shipped inside the
        # signature. -noverify: no chain to check, the certificate itself is the trust anchor.
        r = subprocess.run(
            ["openssl", "cms", "-verify", "-binary", "-inform", "DER", "-in", str(t / "sig.p7s"),
             "-content", str(t / "content"), "-certfile", str(t / "cert.pem"),
             "-nointern", "-noverify", "-out", "/dev/null"],
            capture_output=True, text=True)
    if r.returncode != 0:
        raise SignatureError(f"{Path(path).name}: not signed by the expected key")


def is_signed_by(path: Path, cert_der: bytes) -> bool:
    try:
        verify(path, cert_der)
        return True
    except (SignatureError, OSError):
        return False
