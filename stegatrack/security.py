"""Cryptography for exam keys, patterns, manifests and signed reports.

  patterns   each center's +-1 pattern is HMAC-SHA256 output under a 256-bit
             exam key, so without the key no pattern can be predicted or forged
  sealing    the exam key is stored encrypted (AES-256-GCM, key from the
             passphrase through scrypt), never in plain text
  manifest   SHA-256 of every file in the exam directory, signed, so any edit
             to a page, the center list or the key is detected before tracing
  signing    Ed25519 signatures on manifests and evidence reports: anyone with
             the public key can verify, only the private key holder can sign
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
from pathlib import Path

import numpy as np
from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PATTERN_SCHEME = "hmac-sha256-v1"
KEY_BYTES = 32
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}  # ~32 MB and ~0.1 s per guess
MANIFEST = "manifest.json"
SEALED = "secret.sealed.json"
PLAIN = "secret.key"


class LockedError(Exception):
    """The exam key is sealed and no passphrase has been given."""


class IntegrityError(Exception):
    """A file, signature or passphrase did not verify."""


def b64(data):
    return base64.b64encode(data).decode("ascii")


def unb64(text):
    return base64.b64decode(text.encode("ascii"), validate=True)


def canonical(obj):
    """Byte-exact JSON for signing: sorted keys, no whitespace."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- patterns

def new_key():
    return secrets.token_bytes(KEY_BYTES)


def new_exam_id():
    return secrets.token_hex(8)


def key_id(key):
    """Short public fingerprint of a key, safe to show: reveals nothing about it."""
    d = hashlib.sha256(b"stegatrack/key-id\0" + key).hexdigest()[:8].upper()
    return f"{d[:4]}-{d[4:]}"


def _field(data):
    return struct.pack(">I", len(data)) + data  # length-prefixed, so fields cannot run together


def hmac_pattern(key, exam_id, page, center_code, n):
    """+1 / -1 for each of n slots, from HMAC-SHA256 in counter mode.

    The center's code (not its list position) goes into the input, so
    reordering the center list never changes anyone's pattern.
    """
    out = bytearray()
    block = 0
    while len(out) * 8 < n:
        msg = (_field(b"stegatrack/pattern/v1") + _field(exam_id.encode()) + struct.pack(">I", page)
               + _field(center_code.encode("utf-8")) + struct.pack(">I", block))
        out += hmac.new(key, msg, hashlib.sha256).digest()
        block += 1
    bits = np.unpackbits(np.frombuffer(bytes(out), np.uint8))[:n]
    return (bits.astype(np.int8) * 2 - 1).astype(np.int8)


# ------------------------------------------------------------- key sealing

def _kdf(passphrase, salt, n, r, p):
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                          maxmem=128 * 1024 * 1024, dklen=32)


def seal_key(key, passphrase, exam_id):
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    box = AESGCM(_kdf(passphrase, salt, **SCRYPT))
    ct = box.encrypt(nonce, key, f"stegatrack/secret/v1|{exam_id}".encode())
    return {"version": 1, "kdf": "scrypt", **SCRYPT, "salt": b64(salt), "cipher": "AES-256-GCM",
            "nonce": b64(nonce), "ciphertext": b64(ct), "key_id": key_id(key)}


def open_key(sealed, passphrase, exam_id):
    k = _kdf(passphrase, unb64(sealed["salt"]), sealed["n"], sealed["r"], sealed["p"])
    try:
        return AESGCM(k).decrypt(unb64(sealed["nonce"]), unb64(sealed["ciphertext"]),
                                 f"stegatrack/secret/v1|{exam_id}".encode())
    except InvalidTag:
        raise IntegrityError("wrong passphrase, or the sealed key was altered") from None


def store_key(exam_dir, key, exam_id, passphrase=None):
    """Write the exam key: sealed with a passphrase, or (CLI only) as a plain file."""
    exam_dir = Path(exam_dir)
    if passphrase:
        (exam_dir / SEALED).write_text(json.dumps(seal_key(key, passphrase, exam_id), indent=1),
                                       encoding="utf-8")
    else:
        path = exam_dir / PLAIN
        path.write_bytes(key)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def read_key(exam_dir, exam_id, passphrase=None):
    exam_dir = Path(exam_dir)
    if (exam_dir / SEALED).exists():
        if not passphrase:
            raise LockedError("this exam key is sealed: give its passphrase")
        sealed = json.loads((exam_dir / SEALED).read_text(encoding="utf-8"))
        return open_key(sealed, passphrase, exam_id)
    if (exam_dir / PLAIN).exists():
        return (exam_dir / PLAIN).read_bytes()
    raise IntegrityError("the exam key file is missing")


def is_sealed(exam_dir):
    return (Path(exam_dir) / SEALED).exists()


# ---------------------------------------------------------------- signing

class Signer:
    """An Ed25519 identity: the exam cell's private signing key."""

    def __init__(self, private_key, name="StegaTrack exam cell"):
        self._sk = private_key
        self.name = name
        self.public_bytes = private_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.key_id = key_id(self.public_bytes)

    @classmethod
    def load_or_create(cls, path, passphrase=None, name="StegaTrack exam cell"):
        path = Path(path)
        pw = passphrase.encode("utf-8") if passphrase else None
        if path.exists():
            sk = serialization.load_pem_private_key(path.read_bytes(), password=pw)
        else:
            sk = Ed25519PrivateKey.generate()
            enc = (serialization.BestAvailableEncryption(pw) if pw
                   else serialization.NoEncryption())
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(sk.private_bytes(serialization.Encoding.PEM,
                                              serialization.PrivateFormat.PKCS8, enc))
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        return cls(sk, name)

    def sign(self, obj):
        return {"alg": "Ed25519", "key_id": self.key_id, "signer": self.name,
                "public_key": b64(self.public_bytes), "value": b64(self._sk.sign(canonical(obj)))}


def verify_signature(obj, signature, trusted_public_key=None):
    """True if signature is valid for obj. With trusted_public_key, it must also be ours."""
    if not signature or signature.get("alg") != "Ed25519":
        return False
    pub = unb64(signature["public_key"])
    if trusted_public_key is not None and not hmac.compare_digest(pub, trusted_public_key):
        return False
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(unb64(signature["value"]), canonical(obj))
        return True
    except (InvalidSignature, ValueError):
        return False


# ---------------------------------------------------------------- manifest

def _manifest_files(exam_dir):
    exam_dir = Path(exam_dir)
    return {p.relative_to(exam_dir).as_posix(): sha256_file(p)
            for p in sorted(exam_dir.rglob("*")) if p.is_file() and p.name != MANIFEST}


def write_manifest(exam_dir, signer=None):
    body = {"version": 1, "files": _manifest_files(exam_dir)}
    doc = {**body, "signature": signer.sign(body) if signer else None}
    (Path(exam_dir) / MANIFEST).write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return doc


def manifest_digest(exam_dir):
    path = Path(exam_dir) / MANIFEST
    return sha256_file(path) if path.exists() else None


def check_manifest(exam_dir, trusted_public_key=None):
    """('ok' | 'unsigned' | 'missing' | 'failed', list of problems)."""
    path = Path(exam_dir) / MANIFEST
    if not path.exists():
        return "missing", ["no manifest: this exam key was made before sealing existed"]
    doc = json.loads(path.read_text(encoding="utf-8"))
    body = {"version": doc.get("version"), "files": doc.get("files", {})}
    problems = []
    actual = _manifest_files(exam_dir)
    for name, digest in body["files"].items():
        if name not in actual:
            problems.append(f"missing file: {name}")
        elif not hmac.compare_digest(actual[name], digest):
            problems.append(f"modified file: {name}")
    problems += [f"unexpected file: {n}" for n in actual if n not in body["files"]]
    sig = doc.get("signature")
    if sig is None:
        return ("unsigned" if not problems else "failed"), problems
    if not verify_signature(body, sig, trusted_public_key):
        problems.append("manifest signature is not valid for this exam cell's key")
    return ("ok" if not problems else "failed"), problems
