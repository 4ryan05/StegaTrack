"""StegaTrack demo website: mark a question paper, then trace a leaked photo.

Run:  .venv/Scripts/python -m webapp.server   ->  http://127.0.0.1:5000

Each upload becomes a session folder under webapp/data/<id>/ holding the
private exam key, the marked PDFs and any photos. Keep that folder private.

What gets "encoded": every line of text typed in becomes one copy of the
paper. The copy carries its own secret word-shift pattern, and the text is
stored in the private key against that pattern. Tracing a photo finds the
pattern and so recovers the text, with a false-accusation probability.

Security (see stegatrack/security.py and webapp/auth.py):
  - sign-in with personal accounts, optional two-factor codes, three roles
  - every exam key is sealed with its own passphrase; an unlocked key lives
    only in the memory of the signed-in session that unlocked it
  - every exam directory carries a signed manifest; a changed file blocks tracing
  - every trace produces an Ed25519-signed evidence report anyone can verify
  - every action goes to a hash-chained activity log

Environment:
  STEGATRACK_DEMO=1            demo mode: no sign-in, a fixed demo passphrase
  STEGATRACK_HOST / PORT       bind address (default 127.0.0.1:5000)
  STEGATRACK_TLS_CERT / _KEY   serve HTTPS (required to bind beyond localhost)
  STEGATRACK_SIGNING_PASSPHRASE  encrypts the report-signing key on disk
  STEGATRACK_SIGNER_NAME       name shown on signed reports
"""

import datetime
import functools
import io
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import zipfile
from pathlib import Path

import cv2
import numpy as np
from flask import Flask, abort, g, jsonify, request, send_file, send_from_directory
from flask import session as cookie

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "tools"))

from stegatrack import __version__  # noqa: E402
from stegatrack import exam as exm  # noqa: E402
from stegatrack import security  # noqa: E402
from stegatrack import trace as trc  # noqa: E402
from stegatrack.common import imread, imwrite  # noqa: E402
from simulate_photo import PRESETS, simulate  # noqa: E402
from webapp.auth import ROLE_LABEL, ROLES, Auth, password_problem, qr_data_uri, \
    new_totp_secret, totp_counter, totp_uri  # noqa: E402

DATA = Path(os.environ.get("STEGATRACK_DATA", ROOT / "data"))
DATA.mkdir(parents=True, exist_ok=True)
MAX_PAGES = 30
MAX_COPIES = 100
PREVIEW_W = 1240
DEMO = os.environ.get("STEGATRACK_DEMO") == "1"
DEMO_PASSPHRASE = "stegatrack demo passphrase"
MIN_PASSPHRASE = 12
HOST = os.environ.get("STEGATRACK_HOST", "127.0.0.1")
TLS = (os.environ.get("STEGATRACK_TLS_CERT"), os.environ.get("STEGATRACK_TLS_KEY"))
TLS = TLS if all(TLS) else None
REPORT_FILE = "stegatrack-report.json"

AUTH = Auth(DATA / "_auth")
SIGNER = security.Signer.load_or_create(
    DATA / "_identity" / "signing_key.pem", os.environ.get("STEGATRACK_SIGNING_PASSPHRASE"),
    os.environ.get("STEGATRACK_SIGNER_NAME", "StegaTrack exam cell"))
REPORTS = DATA / "_reports"
REPORTS.mkdir(exist_ok=True)

app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")
app.config.update(MAX_CONTENT_LENGTH=80 * 1024 * 1024, SESSION_COOKIE_NAME="stegatrack",
                  SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                  SESSION_COOKIE_SECURE=bool(TLS))


def _cookie_secret():
    path = DATA / "_auth" / "cookie_secret"
    if not path.exists():
        path.write_bytes(secrets.token_bytes(32))
    return path.read_bytes()


app.secret_key = _cookie_secret()

_lock = threading.Lock()
_status = {}   # session id -> live progress while encoding
_pending = {}  # decode token -> photos read while the matching exam was locked
_seals = {}    # session id -> (file stamp, state, problems)
_demo_sess = {"user": "demo", "unlocked": {}}


class NeedUnlock(Exception):
    def __init__(self, d, retry=None):
        super().__init__(d.name)
        self.d, self.retry = d, retry


@app.errorhandler(NeedUnlock)
def _need_unlock(e):
    return jsonify(error="This paper's exam key is locked. Enter its passphrase.",
                   locked={"id": e.d.name, "title": _meta(e.d)["title"]}, retry=e.retry), 423


# ------------------------------------------------------- request guards

PUBLIC = {"/", "/api/auth/state", "/api/auth/login", "/api/auth/setup", "/api/verify",
          "/api/public-key"}


@app.before_request
def _guard():
    # state-changing requests must come from this page's own script (CSRF)
    if request.method in ("POST", "PUT", "DELETE"):
        if request.headers.get("X-Requested-With") != "StegaTrack":
            abort(403)
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
            abort(403)
    g.user, g.sess = _current()
    if request.path in PUBLIC or request.path.startswith("/static/"):
        return None
    if g.user is None:
        return jsonify(error="Please sign in.", signin=True), 401
    return None


@app.after_request
def _headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; img-src 'self' data: blob:; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; frame-ancestors 'none'; base-uri 'none'")
    if request.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    if TLS:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    return resp


def _current():
    if DEMO:
        return {"name": "demo", "role": "admin"}, _demo_sess
    sess = AUTH.session(cookie.get("t"))
    if not sess:
        return None, None
    u = AUTH.users().get(sess["user"])
    return ({"name": sess["user"], "role": u["role"]}, sess) if u else (None, None)


def need(*roles):
    def wrap(fn):
        @functools.wraps(fn)
        def inner(*a, **kw):
            if g.user is None:
                return jsonify(error="Please sign in.", signin=True), 401
            if g.user["role"] not in roles:
                return jsonify(error="Your role is not allowed to do this."), 403
            return fn(*a, **kw)
        return inner
    return wrap


def _ip():
    return request.remote_addr or ""


def _log(action, detail=""):
    AUTH.log(g.user["name"] if getattr(g, "user", None) else "-", action, detail, _ip())


def _body():
    return request.get_json(force=True, silent=True) or {}


# ---------------------------------------------------------------- helpers

def _sid_dir(sid):
    if not re.fullmatch(r"[0-9a-f]{12}", sid or ""):
        abort(404)
    d = DATA / sid
    if not d.is_dir():
        abort(404)
    return d


def _meta(d):
    return json.loads((d / "session.json").read_text(encoding="utf-8"))


def _save_meta(d, meta):
    (d / "session.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")


def _set(sid, **kw):
    with _lock:
        _status.setdefault(sid, {}).update(kw)


def _code(i):
    return f"COPY-{i + 1:03d}"


def _key_for(d):
    """The unlocked key of this paper in this sign-in session, if any."""
    key = AUTH.unlocked_key(g.sess, d.name)
    if key is None and DEMO and security.is_sealed(d / "key"):
        try:
            key = exm.load_exam(d / "key", DEMO_PASSPHRASE)["key"]
        except security.IntegrityError:
            return None
        AUTH.remember_key(g.sess, d.name, key)
    return key


def _exam(d, need_key=True):
    key = _key_for(d)
    ex = exm.load_exam(d / "key", key=key) if key else exm.load_exam(d / "key")
    if need_key and exm.is_locked(ex):
        raise NeedUnlock(d)
    return ex


def _seal(d):
    """('ok' | 'unsigned' | 'missing' | 'failed', problems), cached until a file changes."""
    kd = d / "key"
    stamp = tuple(sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size)
                         for p in kd.rglob("*") if p.is_file()))
    hit = _seals.get(d.name)
    if hit and hit[0] == stamp:
        return hit[1], hit[2]
    state, problems = security.check_manifest(kd, SIGNER.public_bytes)
    _seals[d.name] = (stamp, state, problems)
    return state, problems


def _summary(d):
    meta = _meta(d)
    out = {k: meta[k] for k in ("id", "title", "created", "state", "copies", "pages", "error")
           if k in meta}
    live = _status.get(meta["id"])
    if live and meta["state"] == "working":
        out["progress"] = live
    kd = d / "key"
    if meta["state"] == "ready" and (kd / "exam.json").exists():
        spec = json.loads((kd / "exam.json").read_text(encoding="utf-8")).get("pattern")
        out["security"] = {
            "scheme": spec["scheme"] if spec else None,
            "key_id": spec["key_id"] if spec else None,
            "sealed": security.is_sealed(kd),
            "locked": bool(spec) and security.is_sealed(kd) and _key_for(d) is None,
            "seal": _seal(d)[0],
        }
    return out


def _seal_or_block(d):
    state, problems = _seal(d)
    if state == "failed":
        _log("trace blocked", f"{_meta(d)['title']}: {'; '.join(problems[:3])}")
        return jsonify(error="Exam key files were modified. Tracing blocked.", seal="failed",
                       problems=problems[:10], paper={"id": d.name, "title": _meta(d)["title"]}), 409
    return None


# ------------------------------------------------------------ sign-in API

@app.get("/api/auth/state")
def auth_state():
    user = None
    if g.user:
        u = AUTH.users().get(g.user["name"], {}) if not DEMO else {}
        user = {**g.user, "role_label": ROLE_LABEL[g.user["role"]], "totp": bool(u.get("totp"))}
    return jsonify(demo=DEMO, setup=not DEMO and AUTH.needs_setup(), user=user,
                   signer={"name": SIGNER.name, "key_id": SIGNER.key_id}, https=bool(TLS),
                   min_password=10, min_passphrase=MIN_PASSPHRASE)


@app.post("/api/auth/setup")
def auth_setup():
    """The very first account, created on an empty install, is an admin."""
    if DEMO or not AUTH.needs_setup():
        abort(403)
    b = _body()
    name, pw = (b.get("username") or "").strip(), b.get("password") or ""
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,32}", name):
        return jsonify(error="User name: 3-32 letters, digits, dots, dashes or underscores."), 400
    if (p := password_problem(pw)):
        return jsonify(error=p), 400
    AUTH.add_user(name, pw, "admin")
    AUTH.log(name, "account created", "first admin (setup)", _ip())
    cookie.clear()
    cookie["t"] = AUTH.start_session(name)
    AUTH.log(name, "signed in", "", _ip())
    return jsonify(ok=True)


@app.post("/api/auth/login")
def auth_login():
    if DEMO:
        return jsonify(ok=True)
    b = _body()
    name, pw, code = (b.get("username") or "").strip(), b.get("password") or "", b.get("code")
    wait = AUTH.blocked_for(f"user:{name.lower()}", f"ip:{_ip()}")
    if wait:
        return jsonify(error=f"Too many attempts. Try again in {wait // 60 + 1} minute(s)."), 429
    res = AUTH.check_login(name, pw, code)
    if res == "need_code":
        return jsonify(need_code=True)
    if res != "ok":
        AUTH.fail(f"user:{name.lower()}", f"ip:{_ip()}")
        AUTH.log(name or "-", "sign-in failed", "wrong password or code", _ip())
        return jsonify(error="Wrong user name, password or code."), 401
    AUTH.clear_failures(f"user:{name.lower()}")
    cookie.clear()  # a fresh token on every sign-in (no session fixation)
    cookie["t"] = AUTH.start_session(name)
    AUTH.log(name, "signed in", "", _ip())
    return jsonify(ok=True)


@app.post("/api/auth/logout")
def auth_logout():
    _log("signed out")
    AUTH.end_session(cookie.get("t"))
    cookie.clear()
    return jsonify(ok=True)


@app.post("/api/account/password")
def change_password():
    if DEMO:
        abort(403)
    b = _body()
    u = AUTH.users()[g.user["name"]]
    from webapp.auth import check_password, hash_password
    if not check_password(b.get("old") or "", u["hash"]):
        return jsonify(error="The current password is wrong."), 400
    if (p := password_problem(b.get("new") or "")):
        return jsonify(error=p), 400
    AUTH.update_user(g.user["name"], hash=hash_password(b["new"]))
    _log("password changed")
    return jsonify(ok=True)


@app.post("/api/account/totp/begin")
def totp_begin():
    if DEMO:
        abort(403)
    secret = new_totp_secret()
    AUTH.pending_totp[g.user["name"]] = secret
    uri = totp_uri(secret, g.user["name"])
    return jsonify(secret=secret, uri=uri, qr=qr_data_uri(uri))


@app.post("/api/account/totp/confirm")
def totp_confirm():
    secret = AUTH.pending_totp.get(g.user["name"])
    if not secret:
        return jsonify(error="Start the set-up again."), 400
    step = totp_counter(secret, _body().get("code"))
    if step is None:
        return jsonify(error="That code is not right. Check the phone's clock and try again."), 400
    AUTH.update_user(g.user["name"], totp=secret, totp_last=step)
    AUTH.pending_totp.pop(g.user["name"], None)
    _log("two-factor enabled")
    return jsonify(ok=True)


# ------------------------------------------------------- admin: users, log

@app.get("/api/users")
@need("admin")
def list_users():
    return jsonify(users=AUTH.public_users(), roles=[{"id": r, "label": ROLE_LABEL[r]} for r in ROLES])


@app.post("/api/users")
@need("admin")
def add_user():
    if DEMO:
        abort(403)
    b = _body()
    name, pw, role = (b.get("username") or "").strip(), b.get("password") or "", b.get("role")
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,32}", name):
        return jsonify(error="User name: 3-32 letters, digits, dots, dashes or underscores."), 400
    if role not in ROLES:
        return jsonify(error="Choose a role."), 400
    if (p := password_problem(pw)):
        return jsonify(error=p), 400
    try:
        AUTH.add_user(name, pw, role)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    _log("user added", f"{name} as {ROLE_LABEL[role]}")
    return jsonify(ok=True)


@app.post("/api/users/<name>")
@need("admin")
def change_user(name):
    b = _body()
    users = AUTH.users()
    if name not in users:
        abort(404)
    if "role" in b:
        if b["role"] not in ROLES:
            abort(400)
        admins = [n for n, u in users.items() if u["role"] == "admin"]
        if users[name]["role"] == "admin" and b["role"] != "admin" and admins == [name]:
            return jsonify(error="Keep at least one admin."), 400
        AUTH.update_user(name, role=b["role"])
        _log("role changed", f"{name} -> {ROLE_LABEL[b['role']]}")
    if b.get("reset_totp"):
        AUTH.update_user(name, totp=None, totp_last=-1)
        _log("two-factor reset", name)
    return jsonify(ok=True)


@app.delete("/api/users/<name>")
@need("admin")
def delete_user(name):
    users = AUTH.users()
    if name not in users:
        abort(404)
    if name == g.user["name"]:
        return jsonify(error="You cannot delete your own account."), 400
    AUTH.delete_user(name)
    _log("user deleted", name)
    return jsonify(ok=True)


@app.get("/api/activity")
@need("admin")
def activity():
    entries, intact = AUTH.read_log()
    return jsonify(entries=entries, intact=intact)


# ------------------------------------------------------------- encoding

def _encode_job(sid, pdf, copies, shift, passphrase, sess):
    d = DATA / sid
    key = d / "key"
    try:
        _set(sid, step="Reading the paper", done=0, total=1)
        n_pages = 0

        def log(msg):
            nonlocal n_pages
            m = re.match(r"page (\d+): (\d+) word slots", msg)
            if m:
                n_pages = int(m.group(1))
                _set(sid, step=f"Analysed page {n_pages}: {m.group(2)} movable words")

        centers = [{"code": _code(i), "name": text} for i, text in enumerate(copies)]
        ex = exm.prepare([pdf], centers, key, 300, shift, passphrase=passphrase, signer=SIGNER,
                         log=log)
        AUTH.remember_key(sess, sid, ex["key"])  # the issuer just typed the passphrase
        pages = [{"n": i + 1, "slots": len(p["slots"])} for i, p in enumerate(ex["pages"])]
        meta = _meta(d)
        meta["pages"] = pages
        _save_meta(d, meta)

        (d / "copies").mkdir(exist_ok=True)
        for i, c in enumerate(centers):
            _set(sid, step=f"Writing copy {i + 1} of {len(centers)}", done=i, total=len(centers))
            exm.write_pdf(exm.marked_pages(ex, i), d / "copies" / f"{c['code']}.pdf")
        meta["state"] = "ready"
        _save_meta(d, meta)
        _set(sid, step="Done", done=len(centers), total=len(centers))
    except Exception as e:  # report to the page instead of dying silently
        traceback.print_exc()
        meta = _meta(d)
        meta["state"], meta["error"] = "failed", str(e)
        _save_meta(d, meta)


@app.post("/api/sessions")
@need("issuer", "admin")
def create_session():
    f = request.files.get("paper")
    if not f or not f.filename.lower().endswith(".pdf"):
        return jsonify(error="Please upload the question paper as a PDF."), 400
    try:
        copies = [c.strip() for c in json.loads(request.form.get("copies", "[]"))]
    except ValueError:
        return jsonify(error="Could not read the messages."), 400
    copies = [c for c in copies if c]
    if not copies:
        return jsonify(error="Type at least one message to encode."), 400
    if len(copies) > MAX_COPIES:
        return jsonify(error=f"At most {MAX_COPIES} copies per paper."), 400
    if len(set(copies)) != len(copies):
        return jsonify(error="Each message must be different, so every copy is unique."), 400
    shift = 3 if request.form.get("strength") == "strong" else 2
    passphrase = request.form.get("passphrase") or ""
    if DEMO and not passphrase:
        passphrase = DEMO_PASSPHRASE
    if len(passphrase) < MIN_PASSPHRASE:
        return jsonify(error=f"The exam key passphrase needs at least {MIN_PASSPHRASE} characters."), 400

    sid = secrets.token_hex(6)
    d = DATA / sid
    d.mkdir()
    pdf = d / "original.pdf"
    f.save(pdf)
    try:
        import pymupdf
        with pymupdf.open(pdf) as doc:
            n = doc.page_count
    except Exception:
        n = 0
    if not 0 < n <= MAX_PAGES:
        return jsonify(error=f"The PDF must have 1 to {MAX_PAGES} pages (this one has {n})."), 400

    title = Path(f.filename).stem.replace("_", " ").strip() or "Question paper"
    _save_meta(d, {"id": sid, "title": title, "created": time.time(), "state": "working",
                   "shift": shift, "page_count": n, "owner": g.user["name"],
                   "copies": [{"code": _code(i), "message": c} for i, c in enumerate(copies)]})
    threading.Thread(target=_encode_job, args=(sid, pdf, copies, shift, passphrase, g.sess),
                     daemon=True).start()
    _log("paper encoded", f"{title}: {len(copies)} copies, {n} pages")
    return jsonify(_summary(d))


@app.get("/api/sessions")
def list_sessions():
    items = []
    for d in sorted(DATA.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if (d / "session.json").exists():
            items.append(_summary(d))
    return jsonify(items)


@app.get("/api/sessions/<sid>")
def get_session(sid):
    return jsonify(_summary(_sid_dir(sid)))


@app.post("/api/sessions/<sid>/unlock")
def unlock(sid):
    d = _sid_dir(sid)
    k = f"unlock:{g.user['name']}"
    wait = AUTH.blocked_for(k)
    if wait:
        return jsonify(error=f"Too many wrong passphrases. Try again in {wait // 60 + 1} minute(s)."), 429
    try:
        ex = exm.load_exam(d / "key", _body().get("passphrase") or "")
    except security.IntegrityError:
        AUTH.fail(k)
        _log("unlock failed", _meta(d)["title"])
        return jsonify(error="That passphrase is not right for this paper."), 403
    if ex["key"] is not None:
        AUTH.remember_key(g.sess, sid, ex["key"])
    AUTH.clear_failures(k)
    _log("exam key unlocked", _meta(d)["title"])
    return jsonify(_summary(d))


@app.delete("/api/sessions/<sid>")
@need("issuer", "admin")
def delete_session(sid):
    import shutil
    d = _sid_dir(sid)
    title = _meta(d)["title"]
    shutil.rmtree(d)
    _status.pop(sid, None)
    _log("paper deleted", title)
    return jsonify(ok=True)


@app.get("/api/sessions/<sid>/copies/<code>.pdf")
@need("issuer", "admin")
def download_copy(sid, code):
    d = _sid_dir(sid)
    meta = _meta(d)
    c = next((c for c in meta["copies"] if c["code"] == code), None)
    if not c:
        abort(404)
    _log("copy downloaded", f"{meta['title']} {code}")
    name = f"{meta['title']} - {c['code']}.pdf"
    return send_file(d / "copies" / f"{code}.pdf", as_attachment=True, download_name=name)


@app.get("/api/sessions/<sid>/copies.zip")
@need("issuer", "admin")
def download_all(sid):
    d = _sid_dir(sid)
    meta = _meta(d)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for c in meta["copies"]:
            z.write(d / "copies" / f"{c['code']}.pdf", f"{c['code']}.pdf")
        z.writestr("messages.csv", "code,message\n" + "".join(
            f"{c['code']},\"{c['message']}\"\n" for c in meta["copies"]))
    buf.seek(0)
    _log("all copies downloaded", meta["title"])
    return send_file(buf, as_attachment=True, download_name=f"{meta['title']} - all copies.zip",
                     mimetype="application/zip")


@app.get("/api/sessions/<sid>/key-backup.zip")
@need("issuer", "admin")
def key_backup(sid):
    """The whole exam directory: pages, sealed key and signed manifest.
    Useless without the passphrase, and any edit to it is detected."""
    d = _sid_dir(sid)
    meta = _meta(d)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted((d / "key").rglob("*")):
            if p.is_file():
                z.write(p, f"exam_key/{p.relative_to(d / 'key').as_posix()}")
    buf.seek(0)
    _log("key backup downloaded", meta["title"])
    return send_file(buf, as_attachment=True, download_name=f"{meta['title']} - exam key (sealed).zip",
                     mimetype="application/zip")


# -------------------------------------------------------------- previews

def _marked(ex, page, idx):
    p = ex["pages"][page]
    img = imread(ex["dir"] / p["image"])
    signs = exm.exam_pattern(ex, page, idx, len(p["slots"]))
    return img, exm.mark_page(img, p["slots"], signs, ex["shift"]), signs


def _reveal(orig, marked, slots, signs):
    """Faded page with each moved word tinted by its direction."""
    g_ = cv2.cvtColor(orig, cv2.COLOR_BGR2GRAY)
    base = cv2.cvtColor((255 - (255 - g_) * 0.35).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    ink = cv2.cvtColor(marked, cv2.COLOR_BGR2GRAY) < 140
    out = base.copy()
    right, left = (26, 83, 180), (158, 94, 47)  # BGR: orange = moved right, blue = left
    for (_, (x0, y0, x1, y1), _), s in zip(slots, signs):
        col = right if s > 0 else left
        m = ink[y0:y1, x0 - 4:x1 + 4]
        region = out[y0:y1, x0 - 4:x1 + 4]
        region[m] = col
        cv2.rectangle(out, (x0 - 8, y0 - 6), (x1 + 8, y1 + 6), col, 2)
    return out


@app.get("/api/sessions/<sid>/preview/<int:page>/<kind>")
@need("issuer", "admin")
def preview(sid, page, kind):
    d = _sid_dir(sid)
    code = request.args.get("copy", _code(0))
    full = request.args.get("full") == "1"
    if kind not in ("original", "marked", "reveal") or not re.fullmatch(r"COPY-\d{3}", code):
        abort(404)
    if kind != "original" and _summary(d).get("security", {}).get("locked"):
        raise NeedUnlock(d)  # cached images of the marks are only shown once unlocked
    cache = d / "previews" / f"{code}_{page}_{kind}{'_full' if full else ''}.png"
    if not cache.exists():
        ex = _exam(d, need_key=kind != "original")
        idx = next((i for i, c in enumerate(ex["centers"]) if c["code"] == code), None)
        if idx is None or not 1 <= page <= len(ex["pages"]):
            abort(404)
        if kind == "original":
            img = imread(ex["dir"] / ex["pages"][page - 1]["image"])
        else:
            orig, marked, signs = _marked(ex, page - 1, idx)
            img = marked if kind == "marked" else _reveal(
                orig, marked, ex["pages"][page - 1]["slots"], signs)
        if not full:
            s = PREVIEW_W / img.shape[1]
            img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        cache.parent.mkdir(exist_ok=True)
        imwrite(cache, img)
    return send_file(cache, max_age=0)


# ---------------------------------------------------------------- tracing

def _result(d, r, photos):
    meta = _meta(d)
    msg = {c["code"]: c["message"] for c in meta["copies"]}
    for group in (r["matched"], r["ranking"]):
        for e in group:
            e["message"] = msg.get(e["code"], e["name"])
    for p, url in zip(r["photos"], photos):
        p["url"] = url
        p.pop("photo", None)
    r["copies_registered"] = len(meta["copies"])
    # z needed for MATCH, with the same correction trace.verdict applies
    read = [p for p in r["photos"] if p.get("slots_read")]
    groups = 1 + (len(read) if len(read) > 1 else 0) + 2 * sum(p["slots_read"] >= 40 for p in read)
    target = np.log10(trc.MATCH_P) - np.log10(len(meta["copies"]) * groups)
    lo, hi = 0.0, 40.0
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if trc._log10_tail(mid) > target else (lo, mid)
    r["z_match"] = round(hi, 2)
    return r


def _sign_report(d, r, evidence, source):
    """Write an Ed25519-signed evidence report and attach its summary to r."""
    meta = _meta(d)
    rid = secrets.token_hex(8)
    spec = json.loads((d / "key" / "exam.json").read_text(encoding="utf-8")).get("pattern") or {}
    entry = lambda e: {"code": e["code"], "message": e["message"], "z": e["z"],  # noqa: E731
                       "log10_false_alarm": e["log10_false_alarm"]}
    report = {
        "type": "stegatrack-evidence-report", "version": 1, "id": rid,
        "issued_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "investigator": g.user["name"], "source": source,
        "paper": {"id": d.name, "title": meta["title"], "key_id": spec.get("key_id"),
                  "pattern_scheme": spec.get("scheme", "legacy"),
                  "exam_key_manifest_sha256": security.manifest_digest(d / "key"),
                  "exam_key_seal": _seal(d)[0]},
        "verdict": r["status"], "decoded": [entry(e) for e in r["matched"]],
        "ranking": [entry(e) for e in r["ranking"]], "z_match": r["z_match"],
        "words_read": r["slots_read"], "copies_registered": r["copies_registered"],
        "tamper": r["tamper"], "evidence": evidence,
        "software": f"StegaTrack {__version__}",
    }
    signed = {"report": report, "signature": SIGNER.sign(report)}
    (REPORTS / f"{rid}.json").write_text(json.dumps(signed, indent=1, ensure_ascii=False),
                                         encoding="utf-8")
    r["report"] = {"id": rid, "issued_at": report["issued_at"], "signer": SIGNER.name,
                   "key_id": SIGNER.key_id, "evidence": evidence}
    r["seal"] = report["paper"]["exam_key_seal"]
    return r


IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")
STATUS_RANK = {"MATCH": 3, "MULTIPLE_MATCHES": 2, "INCONCLUSIVE": 1, "NO_MATCH": 0}


def _save_inputs(files, udir):
    """Uploaded PDFs become one 300 dpi image per page; photos are kept as they are.
    Each upload's SHA-256 goes into the evidence report."""
    paths, urls, evidence = [], [], []
    for f in files:
        ext = Path(f.filename).suffix.lower()
        stem = secrets.token_hex(3)
        if ext == ".pdf":
            src = udir / f"{stem}.pdf"
            f.save(src)
            evidence.append({"name": Path(f.filename).name, "sha256": security.sha256_file(src)})
            for i, (img, _) in enumerate(exm.render_pages([src], 300)):
                if len(paths) >= MAX_PAGES:
                    break
                p = udir / f"{stem}_page{i + 1}.png"
                imwrite(p, img)
                paths.append(p)
        elif ext in IMAGE_EXT:
            p = udir / f"{stem}{ext}"
            f.save(p)
            evidence.append({"name": Path(f.filename).name, "sha256": security.sha256_file(p)})
            paths.append(p)
        else:
            raise ValueError(f"{f.filename} is not a PDF or an image.")
    for p in paths:  # small JPEG for the result card
        img = imread(p)
        s = min(1.0, 900 / max(img.shape[:2]))
        thumb = p.with_name(p.stem + "_thumb.jpg")
        imwrite(thumb, cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA),
                [cv2.IMWRITE_JPEG_QUALITY, 85])
        urls.append(f"/api/uploads/{udir.name}/{thumb.name}")
    return paths, urls, evidence


def _clean_uploads(max_age=6 * 3600):
    import shutil
    root = DATA / "_uploads"
    for d in root.iterdir() if root.is_dir() else ():
        if time.time() - d.stat().st_mtime > max_age:
            shutil.rmtree(d, ignore_errors=True)
    for t in [t for t, p in _pending.items() if time.time() - p["t"] > 900]:
        _pending.pop(t, None)


def _finish_decode(d, ex, readings, photos, urls, evidence, t):
    r = trc.score(ex, readings, photos)
    r["seconds"] = round(time.time() - t, 1)
    r["paper"] = {"id": d.name, "title": _meta(d)["title"]}
    r["inputs"] = len(photos)
    r = _result(d, r, urls)
    r = _sign_report(d, r, evidence, "uploaded files")
    top = r["matched"][0]["code"] if r["matched"] else "-"
    _log("leak traced", f"{_meta(d)['title']}: {r['status']} {top}"
         + (" · TAMPER WARNING" if r["tamper"]["suspected"] else ""))
    return jsonify(r)


@app.post("/api/decode")
@need("investigator", "admin")
def decode():
    """Read the hidden mark from a marked PDF or from photos of a printed copy.

    The paper is found automatically among the saved sessions (the current one
    first). Recognising a page needs no key; scoring does, so if the matching
    paper is locked the photos are kept for a few minutes while the
    investigator enters its passphrase, then scoring resumes.
    """
    files = request.files.getlist("files")[:12]
    if not files:
        return jsonify(error="Add the encoded PDF, or photos of a printed copy."), 400
    _clean_uploads()
    udir = DATA / "_uploads" / secrets.token_hex(6)
    udir.mkdir(parents=True)
    try:
        paths, urls, evidence = _save_inputs(files, udir)
    except Exception as e:
        return jsonify(error=str(e)), 400
    if not paths:
        return jsonify(error="No pages found in the upload."), 400

    first = request.form.get("session", "")
    sessions = [d for d in DATA.iterdir() if (d / "session.json").exists()
                and _meta(d).get("state") == "ready"]
    sessions.sort(key=lambda d: (d.name != first, -d.stat().st_mtime))
    if not sessions:
        return jsonify(error="No encoded papers are saved yet. Encode a paper first."), 400

    t = time.time()
    best = None
    for d in sessions:
        ex = _exam(d, need_key=False)
        readings, photos = trc.read_photos(ex, paths, log=lambda m: None)
        if readings:
            if (blocked := _seal_or_block(d)):
                return blocked
            if exm.is_locked(ex):
                token = secrets.token_hex(8)
                _pending[token] = {"d": d, "readings": readings, "photos": photos, "urls": urls,
                                   "evidence": evidence, "t": time.time(), "user": g.user["name"]}
                raise NeedUnlock(d, retry=token)
            return _finish_decode(d, ex, readings, photos, urls, evidence, t)
        if best is None:
            best = (d, ex, readings, photos)
    d, ex, readings, photos = best  # nothing recognised anywhere: NO_MATCH, no key needed
    return _finish_decode(d, ex, readings, photos, urls, evidence, t)


@app.post("/api/decode/<token>/resume")
@need("investigator", "admin")
def decode_resume(token):
    p = _pending.get(token)
    if not p or p["user"] != g.user["name"]:
        return jsonify(error="That upload has expired. Decode the files again."), 410
    ex = _exam(p["d"])
    _pending.pop(token, None)
    return _finish_decode(p["d"], ex, p["readings"], p["photos"], p["urls"], p["evidence"],
                          time.time())


@app.get("/api/uploads/<token>/<name>")
def upload_file(token, name):
    if not re.fullmatch(r"[0-9a-f]{12}", token) or not re.fullmatch(r"[\w.-]+", name):
        abort(404)
    return send_from_directory(DATA / "_uploads" / token, name, max_age=0)


CROPS = {"full": (0, 0, 1, 1), "half": (0, 0, 1, 0.5), "quarter": (0, 0.1, 1, 0.35),
         "question": (0, 0.2, 1, 0.38)}


@app.post("/api/sessions/<sid>/simulate")
@need("investigator", "admin")
def trace_simulated(sid):
    """Photograph a marked copy with the camera simulator, then trace it."""
    d = _sid_dir(sid)
    body = _body()
    code, page = body.get("copy", _code(0)), int(body.get("page", 1))
    preset, crop = body.get("preset", "good"), body.get("crop", "full")
    if preset not in PRESETS or crop not in CROPS:
        abort(400)
    if (blocked := _seal_or_block(d)):
        return blocked
    ex = _exam(d)
    idx = next((i for i, c in enumerate(ex["centers"]) if c["code"] == code), None)
    if idx is None or not 1 <= page <= len(ex["pages"]):
        abort(404)
    _, marked, _ = _marked(ex, page - 1, idx)
    h, w = marked.shape[:2]
    x0, y0, x1, y1 = CROPS[crop]
    marked = marked[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]
    photo = simulate(marked, preset, seed=secrets.randbits(16))
    pdir = d / "photos"
    pdir.mkdir(exist_ok=True)
    name = f"sim_{code}_p{page}_{preset}_{crop}_{secrets.token_hex(3)}.jpg"
    imwrite(pdir / name, photo, [cv2.IMWRITE_JPEG_QUALITY, 90])
    t = time.time()
    readings, photos = trc.read_photos(ex, [pdir / name], log=lambda m: None)
    r = trc.score(ex, readings, photos)
    r["seconds"] = round(time.time() - t, 1)
    r["truth"] = code
    r = _result(d, r, [f"/api/sessions/{sid}/photos/{name}"])
    r = _sign_report(d, r, [{"name": name, "sha256": security.sha256_file(pdir / name)}],
                     f"simulated photo ({preset}, {crop})")
    _log("simulated leak traced", f"{_meta(d)['title']} {code}: {r['status']}")
    return jsonify(r)


@app.get("/api/sessions/<sid>/photos/<name>")
def photo(sid, name):
    d = _sid_dir(sid)
    if not re.fullmatch(r"[\w.-]+", name):
        abort(404)
    return send_from_directory(d / "photos", name, max_age=0)


# ------------------------------------------------------- signed reports

def _report_pdf(signed):
    """Readable report with the signed JSON embedded as an attachment."""
    import pymupdf
    r = signed["report"]
    lines = [
        ("StegaTrack evidence report", 18), (f"Report {r['id']} · issued {r['issued_at']}", 10),
        (f"Signed by {signed['signature']['signer']} · signing key {signed['signature']['key_id']}", 10),
        ("", 8), (f"Paper: {r['paper']['title']}  (exam key {r['paper']['key_id']}, "
                  f"seal {r['paper']['exam_key_seal']})", 11),
        (f"Verdict: {r['verdict']}", 14),
    ]
    for e in r["decoded"]:
        lines.append((f"   {e['code']} · {e['message']} · z = {e['z']} · "
                      f"false-accusation chance 1e{e['log10_false_alarm']:.0f}", 11))
    lines += [(f"Words read: {r['words_read']} · MATCH threshold z = {r['z_match']} · "
               f"registered copies: {r['copies_registered']}", 10),
              (f"Tamper check: {'SUSPECTED - ' + '; '.join(r['tamper']['reasons']) if r['tamper']['suspected'] else 'no sign of alteration'}", 10),
              ("", 8), ("Ranking", 12)]
    lines += [(f"   {e['code']:<10} z = {e['z']:>6}   {e['message']}", 10) for e in r["ranking"]]
    lines += [("", 8), ("Evidence (SHA-256 of each uploaded file)", 12)]
    lines += [(f"   {e['name']}", 10) for e in r["evidence"]]
    lines += [(f"   {e['sha256']}", 8) for e in r["evidence"]]
    lines += [("", 8), (f"Investigator: {r['investigator']} · source: {r['source']} · {r['software']}", 9),
              ("The signed original of this report is attached to this PDF as "
               f"{REPORT_FILE}. Check it on the StegaTrack 'Verify a report' page:", 9),
              ("only that attachment is authoritative; the text above is a readable copy.", 9)]
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    y = 56
    for text, size in lines:
        if y > 800:
            page, y = doc.new_page(width=595, height=842), 56
        if text:
            page.insert_text((48, y), text, fontsize=size, fontname="helv")
        y += size * 1.55
    doc.embfile_add(REPORT_FILE, json.dumps(signed, ensure_ascii=False).encode("utf-8"),
                    filename=REPORT_FILE, desc="Ed25519-signed StegaTrack evidence report")
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out


@app.get("/api/reports/<rid>.<fmt>")
@need("investigator", "admin")
def report_file(rid, fmt):
    if not re.fullmatch(r"[0-9a-f]{16}", rid) or fmt not in ("json", "pdf"):
        abort(404)
    path = REPORTS / f"{rid}.json"
    if not path.exists():
        abort(404)
    signed = json.loads(path.read_text(encoding="utf-8"))
    _log("report downloaded", f"{rid}.{fmt}")
    if fmt == "json":
        return send_file(path, as_attachment=True, download_name=f"stegatrack-report-{rid}.json",
                         mimetype="application/json")
    return send_file(io.BytesIO(_report_pdf(signed)), as_attachment=True,
                     download_name=f"stegatrack-report-{rid}.pdf", mimetype="application/pdf")


@app.get("/api/public-key")
def public_key():
    return jsonify(signer=SIGNER.name, key_id=SIGNER.key_id, alg="Ed25519",
                   public_key=security.b64(SIGNER.public_bytes))


@app.post("/api/verify")
def verify_report():
    """Anyone may check a report: no sign-in and no secret is needed."""
    f = request.files.get("file")
    if not f:
        return jsonify(error="Choose a report file (PDF or JSON)."), 400
    raw = f.read(10 * 1024 * 1024)
    try:
        if raw[:5] == b"%PDF-":
            import pymupdf
            with pymupdf.open(stream=raw, filetype="pdf") as doc:
                if REPORT_FILE not in doc.embfile_names():
                    raise ValueError("this PDF has no signed StegaTrack report attached")
                raw = doc.embfile_get(REPORT_FILE)
        signed = json.loads(raw.decode("utf-8"))
        report, sig = signed["report"], signed["signature"]
        if report.get("type") != "stegatrack-evidence-report":
            raise ValueError("not a StegaTrack evidence report")
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as e:
        AUTH.log(g.user["name"] if g.user else "-", "report checked", "unreadable file", _ip())
        return jsonify(valid=False, reason=f"Could not read a signed report: {e}"), 200
    ours = security.verify_signature(report, sig, SIGNER.public_bytes)
    anyone = ours or security.verify_signature(report, sig)
    if ours:
        reason = f"Genuine and unaltered. Signed by {SIGNER.name} (key {SIGNER.key_id})."
    elif anyone:
        reason = (f"The signature is valid, but it was made with key {sig.get('key_id')}, "
                  f"not this exam cell's key {SIGNER.key_id}.")
    else:
        reason = "This report has been altered, or it was not issued by this exam cell."
    AUTH.log(g.user["name"] if g.user else "-", "report checked",
             f"{report.get('id', '?')}: {'genuine' if ours else 'NOT valid'}", _ip())
    summary = {k: report.get(k) for k in ("id", "issued_at", "investigator", "verdict", "decoded",
                                          "words_read", "evidence", "tamper", "source")}
    summary["paper"] = (report.get("paper") or {}).get("title")
    return jsonify(valid=ours, signed_elsewhere=anyone and not ours, reason=reason, report=summary)


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


def main():
    local = HOST in ("127.0.0.1", "localhost", "::1")
    if not local and not TLS and os.environ.get("STEGATRACK_ALLOW_HTTP") != "1":
        sys.exit("Refusing to serve on a network address without HTTPS. Set STEGATRACK_TLS_CERT "
                 "and STEGATRACK_TLS_KEY, or keep STEGATRACK_HOST=127.0.0.1.")
    if DEMO:
        print(" * DEMO MODE: sign-in and passphrases are skipped. Never use it for a real exam.")
    print(f" * Report signing key {SIGNER.key_id} ({SIGNER.name})")
    app.run(host=HOST, port=int(os.environ.get("PORT", 5000)), debug=False, threaded=True,
            ssl_context=TLS)


if __name__ == "__main__":
    main()
