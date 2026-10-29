"""Accounts, two-factor login, roles and a tamper-evident activity log.

  passwords   scrypt hashes (salted, memory-hard), never stored or logged
  two-factor  TOTP codes (RFC 6238) from any authenticator app
  sessions    random server-side tokens; idle and absolute expiry; the
              unlocked exam keys of a login live only in that session's memory
  roles       issuer (creates marked papers), investigator (traces leaks),
              admin (everything, plus users and the activity log)
  log         append-only JSON lines, each entry hashing the one before it,
              so deleting or editing an entry breaks the chain
"""

import base64
import hashlib
import hmac
import io
import json
import secrets
import struct
import threading
import time
from pathlib import Path

from stegatrack.security import b64, canonical, unb64

ROLES = ("admin", "issuer", "investigator")
ROLE_LABEL = {"admin": "Admin", "issuer": "Issuer", "investigator": "Investigator"}
MIN_PASSWORD = 10
IDLE_SECONDS = 30 * 60
MAX_SECONDS = 12 * 3600
UNLOCK_SECONDS = 30 * 60
FAIL_LIMIT, FAIL_WINDOW, LOCKOUT = 5, 15 * 60, 5 * 60
IP_FAIL_LIMIT = 20  # higher: on a local install every user shares one address
SCRYPT = (2 ** 15, 8, 1)


# ---------------------------------------------------------------- passwords

def hash_password(password):
    n, r, p = SCRYPT
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                        maxmem=128 * 1024 * 1024, dklen=32)
    return f"scrypt${n}${r}${p}${b64(salt)}${b64(dk)}"


def check_password(password, stored):
    try:
        _, n, r, p, salt, dk = stored.split("$")
        got = hashlib.scrypt(password.encode("utf-8"), salt=unb64(salt), n=int(n), r=int(r),
                             p=int(p), maxmem=128 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(got, unb64(dk))
    except (ValueError, TypeError):
        return False


_DUMMY = hash_password(secrets.token_hex(16))  # equal timing for unknown users


def password_problem(password):
    if len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if password.lower() in ("password12", "1234567890", "qwertyuiop", "stegatrack1"):
        return "That password is too common."
    return None


# ------------------------------------------------------------------- TOTP

def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _hotp(secret, counter):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    d = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = d[-1] & 0x0F
    return f"{(struct.unpack('>I', d[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def totp_counter(secret, code, last_used=-1, now=None, window=1):
    """The time step a code is valid for (+-30 s of drift), or None.
    A step at or before last_used is refused, so a code works only once."""
    code = (code or "").strip().replace(" ", "")
    if not (len(code) == 6 and code.isdigit()):
        return None
    step = int((now or time.time()) // 30)
    for c in range(step - window, step + window + 1):
        if c > last_used and hmac.compare_digest(_hotp(secret, c), code):
            return c
    return None


def totp_uri(secret, username):
    return f"otpauth://totp/StegaTrack:{username}?secret={secret}&issuer=StegaTrack"


def qr_data_uri(text):
    import qrcode
    img = qrcode.make(text, box_size=6, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


# ------------------------------------------------------------------ store

class Auth:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.users_path = self.root / "users.json"
        self.log_path = self.root / "activity.jsonl"
        self._lock = threading.RLock()
        self.sessions = {}    # token -> {user, created, seen, unlocked: {sid: (key, until)}}
        self.failures = {}    # name or ip -> [timestamps]
        self.pending_totp = {}  # username -> secret being set up

    # users ------------------------------------------------------------
    def users(self):
        if not self.users_path.exists():
            return {}
        return json.loads(self.users_path.read_text(encoding="utf-8"))

    def _save_users(self, users):
        tmp = self.users_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(users, indent=1), encoding="utf-8")
        tmp.replace(self.users_path)

    def needs_setup(self):
        return not self.users()

    def add_user(self, name, password, role):
        with self._lock:
            users = self.users()
            if name in users:
                raise ValueError("That user name is taken.")
            users[name] = {"hash": hash_password(password), "role": role, "totp": None,
                           "totp_last": -1, "created": time.time()}
            self._save_users(users)

    def update_user(self, name, **fields):
        with self._lock:
            users = self.users()
            if name not in users:
                raise KeyError(name)
            users[name].update(fields)
            self._save_users(users)

    def delete_user(self, name):
        with self._lock:
            users = self.users()
            users.pop(name, None)
            self._save_users(users)
            for t in [t for t, s in self.sessions.items() if s["user"] == name]:
                self.sessions.pop(t, None)

    def public_users(self):
        return [{"name": n, "role": u["role"], "totp": bool(u.get("totp")),
                 "created": u.get("created")} for n, u in sorted(self.users().items())]

    # rate limiting ----------------------------------------------------
    def blocked_for(self, *keys):
        now = time.time()
        wait = 0
        for k in keys:
            recent = [t for t in self.failures.get(k, []) if now - t < FAIL_WINDOW]
            self.failures[k] = recent
            if len(recent) >= (IP_FAIL_LIMIT if k.startswith("ip:") else FAIL_LIMIT):
                wait = max(wait, int(recent[-1] + LOCKOUT - now))
        return max(0, wait)

    def fail(self, *keys):
        for k in keys:
            self.failures.setdefault(k, []).append(time.time())

    def clear_failures(self, *keys):
        for k in keys:
            self.failures.pop(k, None)

    # login ------------------------------------------------------------
    def check_login(self, name, password, code):
        """'ok' | 'need_code' | 'bad'. Takes the same time for unknown users."""
        users = self.users()
        u = users.get(name)
        if not check_password(password, u["hash"] if u else _DUMMY) or not u:
            return "bad"
        if u.get("totp"):
            if not code:
                return "need_code"
            step = totp_counter(u["totp"], code, u.get("totp_last", -1))
            if step is None:
                return "bad"
            self.update_user(name, totp_last=step)
        return "ok"

    def start_session(self, name):
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self.sessions[token] = {"user": name, "created": now, "seen": now, "unlocked": {}}
        return token

    def session(self, token):
        """The live session for a token, or None if missing, idle or too old."""
        with self._lock:
            s = self.sessions.get(token or "")
            now = time.time()
            if not s:
                return None
            if now - s["seen"] > IDLE_SECONDS or now - s["created"] > MAX_SECONDS \
                    or s["user"] not in self.users():
                self.sessions.pop(token, None)
                return None
            s["seen"] = now
            return s

    def end_session(self, token):
        with self._lock:
            self.sessions.pop(token or "", None)

    # unlocked exam keys (memory only) ---------------------------------
    @staticmethod
    def remember_key(sess, sid, key):
        sess["unlocked"][sid] = (key, time.time() + UNLOCK_SECONDS)

    @staticmethod
    def unlocked_key(sess, sid):
        entry = sess["unlocked"].get(sid) if sess else None
        if not entry:
            return None
        key, until = entry
        if time.time() > until:
            sess["unlocked"].pop(sid, None)
            return None
        return key

    # activity log -----------------------------------------------------
    def log(self, user, action, detail="", ip=""):
        with self._lock:
            prev = "0" * 64
            if self.log_path.exists():
                lines = self.log_path.read_text(encoding="utf-8").splitlines()
                if lines:
                    prev = json.loads(lines[-1])["hash"]
            entry = {"t": round(time.time(), 3), "user": user or "-", "action": action,
                     "detail": detail, "ip": ip, "prev": prev}
            entry["hash"] = hashlib.sha256(prev.encode() + canonical(entry)).hexdigest()
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")

    def read_log(self, limit=300):
        """(entries newest first, chain intact?)."""
        if not self.log_path.exists():
            return [], True
        entries = [json.loads(l) for l in self.log_path.read_text(encoding="utf-8").splitlines() if l]
        prev, intact = "0" * 64, True
        for e in entries:
            body = {k: v for k, v in e.items() if k != "hash"}
            ok = e.get("prev") == prev and hmac.compare_digest(
                hashlib.sha256(prev.encode() + canonical(body)).hexdigest(), e.get("hash", ""))
            intact = intact and ok
            prev = e.get("hash", "")
        return list(reversed(entries))[:limit], intact
