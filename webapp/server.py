"""StegaTrack demo website: mark a question paper, then trace a leaked photo.

Run:  .venv/Scripts/python -m webapp.server   ->  http://127.0.0.1:5000

Each upload becomes a session folder under webapp/data/<id>/ holding the
private exam key, the marked PDFs and any photos. Keep that folder private.

What gets "encoded": every line of text typed in becomes one copy of the
paper. The copy carries its own secret word-shift pattern, and the text is
stored in the private key against that pattern. Tracing a photo finds the
pattern and so recovers the text, with a false-accusation probability.
"""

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
from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "tools"))

from stegatrack import exam as exm  # noqa: E402
from stegatrack import trace as trc  # noqa: E402
from stegatrack.common import imread, imwrite, pattern  # noqa: E402
from simulate_photo import PRESETS, simulate  # noqa: E402

DATA = Path(os.environ.get("STEGATRACK_DATA", ROOT / "data"))
DATA.mkdir(parents=True, exist_ok=True)
MAX_PAGES = 30
MAX_COPIES = 100
PREVIEW_W = 1240
PASSWORD = os.environ.get("STEGATRACK_PASSWORD")  # set it when the site is public

app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 80 * 1024 * 1024


@app.before_request
def _require_password():
    """Optional HTTP basic auth: any user name, the password from STEGATRACK_PASSWORD."""
    if not PASSWORD:
        return None
    auth = request.authorization
    if auth and secrets.compare_digest(auth.password or "", PASSWORD):
        return None
    return Response("Password required", 401, {"WWW-Authenticate": 'Basic realm="StegaTrack"'})

_lock = threading.Lock()
_status = {}  # session id -> live progress while encoding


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


def _summary(d):
    meta = _meta(d)
    out = {k: meta[k] for k in ("id", "title", "created", "state", "copies", "pages", "error")
           if k in meta}
    live = _status.get(meta["id"])
    if live and meta["state"] == "working":
        out["progress"] = live
    return out


# ------------------------------------------------------------- encoding

def _encode_job(sid, pdf, copies, shift):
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
        ex = exm.prepare([pdf], centers, key, 300, shift, None, log=log)
        ex = exm.load_exam(key)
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
                   "shift": shift, "page_count": n,
                   "copies": [{"code": _code(i), "message": c} for i, c in enumerate(copies)]})
    threading.Thread(target=_encode_job, args=(sid, pdf, copies, shift), daemon=True).start()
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


@app.delete("/api/sessions/<sid>")
def delete_session(sid):
    import shutil
    shutil.rmtree(_sid_dir(sid))
    _status.pop(sid, None)
    return jsonify(ok=True)


@app.get("/api/sessions/<sid>/copies/<code>.pdf")
def download_copy(sid, code):
    d = _sid_dir(sid)
    meta = _meta(d)
    c = next((c for c in meta["copies"] if c["code"] == code), None)
    if not c:
        abort(404)
    name = f"{meta['title']} - {c['code']}.pdf"
    return send_file(d / "copies" / f"{code}.pdf", as_attachment=True, download_name=name)


@app.get("/api/sessions/<sid>/copies.zip")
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
    return send_file(buf, as_attachment=True, download_name=f"{meta['title']} - all copies.zip",
                     mimetype="application/zip")


# -------------------------------------------------------------- previews

def _marked(ex, page, idx):
    p = ex["pages"][page]
    img = imread(ex["dir"] / p["image"])
    signs = pattern(ex["seed"], page, idx, len(p["slots"]))
    return img, exm.mark_page(img, p["slots"], signs, ex["shift"]), signs


def _reveal(orig, marked, slots, signs):
    """Faded page with each moved word tinted by its direction."""
    g = cv2.cvtColor(orig, cv2.COLOR_BGR2GRAY)
    base = cv2.cvtColor((255 - (255 - g) * 0.35).astype(np.uint8), cv2.COLOR_GRAY2BGR)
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
def preview(sid, page, kind):
    d = _sid_dir(sid)
    code = request.args.get("copy", _code(0))
    full = request.args.get("full") == "1"
    if kind not in ("original", "marked", "reveal") or not re.fullmatch(r"COPY-\d{3}", code):
        abort(404)
    cache = d / "previews" / f"{code}_{page}_{kind}{'_full' if full else ''}.png"
    if not cache.exists():
        ex = exm.load_exam(d / "key")
        idx = next((i for i, c in enumerate(ex["centers"]) if c["code"] == code), None)
        if idx is None or not 1 <= page <= len(ex["pages"]):
            abort(404)
        orig, marked, signs = _marked(ex, page - 1, idx)
        img = {"original": orig, "marked": marked}.get(kind)
        if img is None:
            img = _reveal(orig, marked, ex["pages"][page - 1]["slots"], signs)
        if not full:
            s = PREVIEW_W / img.shape[1]
            img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        cache.parent.mkdir(exist_ok=True)
        imwrite(cache, img)
    return send_file(cache, max_age=3600)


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


IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")
STATUS_RANK = {"MATCH": 3, "MULTIPLE_MATCHES": 2, "INCONCLUSIVE": 1, "NO_MATCH": 0}


def _save_inputs(files, udir):
    """Uploaded PDFs become one 300 dpi image per page; photos are kept as they are."""
    paths, urls = [], []
    for f in files:
        ext = Path(f.filename).suffix.lower()
        stem = secrets.token_hex(3)
        if ext == ".pdf":
            src = udir / f"{stem}.pdf"
            f.save(src)
            for i, (img, _) in enumerate(exm.render_pages([src], 300)):
                if len(paths) >= MAX_PAGES:
                    break
                p = udir / f"{stem}_page{i + 1}.png"
                imwrite(p, img)
                paths.append(p)
        elif ext in IMAGE_EXT:
            p = udir / f"{stem}{ext}"
            f.save(p)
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
    return paths, urls


def _clean_uploads(max_age=6 * 3600):
    import shutil
    root = DATA / "_uploads"
    for d in root.iterdir() if root.is_dir() else ():
        if time.time() - d.stat().st_mtime > max_age:
            shutil.rmtree(d, ignore_errors=True)


@app.post("/api/decode")
def decode():
    """Read the hidden mark from a marked PDF or from photos of a printed copy.

    The paper is found automatically among the saved sessions (the current one
    first), so the decoder does not need to be told which copy or paper it is.
    """
    files = request.files.getlist("files")[:12]
    if not files:
        return jsonify(error="Add the encoded PDF, or photos of a printed copy."), 400
    _clean_uploads()
    udir = DATA / "_uploads" / secrets.token_hex(6)
    udir.mkdir(parents=True)
    try:
        paths, urls = _save_inputs(files, udir)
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
        r = trc.trace(d / "key", paths, log=lambda m: None)
        recognised = sum(p["page"] is not None for p in r["photos"])
        top = r["ranking"][0]["z"] if r["ranking"] else 0.0
        key = (recognised > 0, STATUS_RANK[r["status"]], top)
        if best is None or key > best[0]:
            best = (key, d, r)
        if r["status"] == "MATCH":
            break  # a MATCH already has a < 1e-6 chance of being wrong
    _, d, r = best
    r["seconds"] = round(time.time() - t, 1)
    r["paper"] = {"id": d.name, "title": _meta(d)["title"]}
    r["inputs"] = len(paths)
    return jsonify(_result(d, r, urls))


@app.get("/api/uploads/<token>/<name>")
def upload_file(token, name):
    if not re.fullmatch(r"[0-9a-f]{12}", token) or not re.fullmatch(r"[\w.-]+", name):
        abort(404)
    return send_from_directory(DATA / "_uploads" / token, name, max_age=3600)


CROPS = {"full": (0, 0, 1, 1), "half": (0, 0, 1, 0.5), "quarter": (0, 0.1, 1, 0.35),
         "question": (0, 0.2, 1, 0.38)}


@app.post("/api/sessions/<sid>/simulate")
def trace_simulated(sid):
    """Photograph a marked copy with the camera simulator, then trace it."""
    d = _sid_dir(sid)
    body = request.get_json(force=True)
    code, page = body.get("copy", _code(0)), int(body.get("page", 1))
    preset, crop = body.get("preset", "good"), body.get("crop", "full")
    if preset not in PRESETS or crop not in CROPS:
        abort(400)
    ex = exm.load_exam(d / "key")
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
    r = trc.trace(d / "key", [pdir / name], log=lambda m: None)
    r["seconds"] = round(time.time() - t, 1)
    r["truth"] = code
    return jsonify(_result(d, r, [f"/api/sessions/{sid}/photos/{name}"]))


@app.get("/api/sessions/<sid>/photos/<name>")
def photo(sid, name):
    d = _sid_dir(sid)
    if not re.fullmatch(r"[\w.-]+", name):
        abort(404)
    return send_from_directory(d / "photos", name, max_age=3600)


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False, threaded=True)
