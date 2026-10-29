"""Exam set-up and per-center marked PDFs.

An exam directory holds everything needed to trace a leak (keep it private):
  exam.json            centers, parameters, word slots per page
  pages/page_NNN.png   clean rendered pages
  features/page_NNN.npz  SIFT features used to recognise pages in photos
  secret.sealed.json   the 256-bit exam key, encrypted with a passphrase
                       (or secret.key, unencrypted, when no passphrase is set)
  manifest.json        SHA-256 of every file above, optionally signed
"""

import json
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from . import security
from .common import imread, imwrite, pattern
from .layout import find_slots, to_gray
from .security import LockedError  # noqa: F401  (re-exported for callers)

EXAM_VERSION = 2
FEATURE_WORK = 2000   # long side (px) that page features are computed at
FEATURE_COUNT = 15000


# ------------------------------------------------------------------ input

def render_pages(sources, dpi):
    """Yield (BGR image, (width_pt, height_pt)) for PDFs and/or image files."""
    for src in sources:
        src = Path(src)
        if src.suffix.lower() == ".pdf":
            with pymupdf.open(src) as doc:
                for page in doc:
                    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
                    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3)
                    yield cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), (page.rect.width, page.rect.height)
        else:
            img = imread(src)
            yield img, (img.shape[1] * 72 / dpi, img.shape[0] * 72 / dpi)


def read_centers(spec):
    """Centers from a CSV/text file (code[,name] per line) or a count like '500'."""
    if str(spec).isdigit():
        n = int(spec)
        return [{"code": f"C{i + 1:04d}", "name": ""} for i in range(n)]
    centers = []
    for line in Path(spec).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        code, _, name = (p.strip() for p in line.partition(","))
        if code.lower() == "code":  # header row
            continue
        centers.append({"code": code, "name": name})
    codes = [c["code"] for c in centers]
    if len(set(codes)) != len(codes):
        raise ValueError("center codes must be unique")
    if not centers:
        raise ValueError(f"no centers found in {spec}")
    return centers


def page_features(gray):
    s = FEATURE_WORK / max(gray.shape)
    small = cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    kp, des = cv2.SIFT_create(nfeatures=FEATURE_COUNT).detectAndCompute(small, None)
    pts = np.float32([k.pt for k in kp]) / s  # in full-resolution page pixels
    return pts, np.clip(des, 0, 255).astype(np.uint8)


# ---------------------------------------------------------------- prepare

def prepare(sources, centers, out_dir, dpi=300, shift=2, key=None, passphrase=None,
            signer=None, log=print):
    """Analyse the paper and write the exam directory.

    Patterns come from HMAC-SHA256 under a fresh 256-bit key (or `key`, for
    reproducible tests). With a passphrase the key is stored sealed; with a
    signer the manifest is signed.
    """
    out = Path(out_dir)
    (out / "pages").mkdir(parents=True, exist_ok=True)
    (out / "features").mkdir(exist_ok=True)
    pages = []
    for i, (img, size_pt) in enumerate(render_pages(sources, dpi)):
        gray = to_gray(img)
        try:
            slots, ch = find_slots(gray, shift)
        except ValueError:  # blank page
            slots, ch = [], 0.0
        name = f"page_{i + 1:03d}"
        imwrite(out / "pages" / f"{name}.png", img)
        pts, des = page_features(gray)
        np.savez_compressed(out / "features" / f"{name}.npz", pts=pts, des=des)
        pages.append({"image": f"pages/{name}.png", "features": f"features/{name}.npz",
                      "size_pt": size_pt, "char_height": ch, "slots": slots})
        log(f"page {i + 1}: {len(slots)} word slots")
    if not pages:
        raise ValueError("no pages found")
    key = key or security.new_key()
    exam_id = security.new_exam_id()
    exam = {"version": EXAM_VERSION, "dpi": dpi, "shift": shift,
            "pattern": {"scheme": security.PATTERN_SCHEME, "exam_id": exam_id,
                        "key_id": security.key_id(key)},
            "centers": centers, "pages": pages}
    (out / "exam.json").write_text(json.dumps(exam), encoding="utf-8")
    security.store_key(out, key, exam_id, passphrase)
    security.write_manifest(out, signer)
    exam["dir"], exam["key"] = out, key
    return exam


def load_exam(exam_dir, passphrase=None, key=None):
    """Read an exam directory. A sealed key is opened only if a passphrase
    (or the already-unlocked key) is given; otherwise the exam loads locked,
    which is enough to recognise pages but not to mark or score them."""
    exam_dir = Path(exam_dir)
    exam = json.loads((exam_dir / "exam.json").read_text(encoding="utf-8"))
    if exam.get("version") != EXAM_VERSION:
        raise ValueError("exam directory was made by an incompatible version")
    exam["dir"] = exam_dir
    exam["key"] = None
    spec = exam.get("pattern")
    if spec:
        if key is not None:
            if security.key_id(key) != spec["key_id"]:
                raise security.IntegrityError("this key does not belong to this exam")
            exam["key"] = key
        else:
            try:
                exam["key"] = security.read_key(exam_dir, spec["exam_id"], passphrase)
            except LockedError:
                pass
            else:
                if security.key_id(exam["key"]) != spec["key_id"]:
                    raise security.IntegrityError("the stored key does not belong to this exam")
    return exam


def is_locked(exam):
    return bool(exam.get("pattern")) and exam.get("key") is None


def exam_pattern(exam, page, center_index, n):
    """The +-1 pattern of one center on one page."""
    spec = exam.get("pattern")
    if not spec:  # exams made before keyed patterns
        return pattern(exam["seed"], page, center_index, n)
    if exam.get("key") is None:
        raise LockedError("this exam key is sealed: give its passphrase")
    return security.hmac_pattern(exam["key"], spec["exam_id"], page,
                                 exam["centers"][center_index]["code"], n)


# ------------------------------------------------------------------ embed

def _move_word(out, box, s, d, halo=2):
    """Move only the ink of one word by s pixels, leaving the paper in place.

    The page is treated as paper x ink transmission. The paper under the word
    (watermarks, scan texture, tint) is rebuilt by inpainting, then the ink
    layer alone is shifted and multiplied back on, so nothing in the
    background moves and no patch or edge is left behind.
    """
    x0, y0, x1, y1 = box
    pad = d + halo + 1
    ya, yb, xa, xb = y0 - halo, y1 + halo, x0 - pad, x1 + pad
    reg = out[ya:yb, xa:xb]
    gray = reg.min(axis=2) if reg.ndim == 3 else reg
    word = gray[halo:-halo, pad:-pad]
    ink = np.zeros(gray.shape, np.uint8)
    ink[halo:-halo, pad:-pad] = word < (int(word.min()) + int(word.max())) / 2
    ink = cv2.dilate(ink, np.ones((2 * halo + 1, 2 * halo + 1), np.uint8))  # anti-aliased edges
    paper = cv2.inpaint(reg, ink, 3, cv2.INPAINT_TELEA).astype(np.float32)
    trans = np.clip(reg.astype(np.float32) / np.maximum(paper, 1), 0, 1)
    if reg.ndim == 3:
        m = ink.astype(bool)[..., None]
    else:
        m = ink.astype(bool)
    trans = np.where(m, trans, 1.0)
    moved = np.ones_like(trans)
    if s > 0:
        moved[:, s:] = trans[:, :-s]
    else:
        moved[:, :s] = trans[:, -s:]
    out[ya:yb, xa:xb] = np.clip(paper * moved + 0.5, 0, 255).astype(np.uint8)


def mark_page(img, slots, signs, shift):
    """Move each slot's middle word by +-shift pixels."""
    out = img.copy()
    for (_, box, _), sgn in zip(slots, signs):
        _move_word(out, box, shift * int(sgn), shift)
    return out


def marked_pages(exam, center_index):
    for p, page in enumerate(exam["pages"]):
        img = imread(exam["dir"] / page["image"])
        signs = exam_pattern(exam, p, center_index, len(page["slots"]))
        yield mark_page(img, page["slots"], signs, exam["shift"]), page["size_pt"]


def write_pdf(pages, path):
    doc = pymupdf.open()
    for img, (w_pt, h_pt) in pages:
        if (img[..., 0] == img[..., 1]).all() and (img[..., 1] == img[..., 2]).all():
            img = img[..., 0]  # grayscale page: a third of the size
        ok, png = cv2.imencode(".png", img)
        page = doc.new_page(width=w_pt, height=h_pt)
        page.insert_image(page.rect, stream=png.tobytes())
    doc.save(str(path), deflate=True, garbage=3)
    doc.close()


def _embed_one(exam_dir, key, index, path):
    write_pdf(marked_pages(load_exam(exam_dir, key=key), index), path)
    return path


def embed(exam_dir, out_dir, codes=None, workers=1, passphrase=None, log=print):
    exam = load_exam(exam_dir, passphrase)
    if is_locked(exam):
        raise LockedError("this exam key is sealed: give its passphrase")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    index = {c["code"]: i for i, c in enumerate(exam["centers"])}
    wanted = codes or list(index)
    missing = [c for c in wanted if c not in index]
    if missing:
        raise ValueError(f"unknown center codes: {', '.join(missing)}")
    jobs = [(exam_dir, exam["key"], index[c], out / f"{_safe(c)}.pdf") for c in wanted]
    if workers <= 1:
        for job in jobs:
            log(f"wrote {_embed_one(*job)}")
        return
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(workers) as pool:
        for path in pool.map(_embed_one, *zip(*jobs)):
            log(f"wrote {path}")


def _safe(code):
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in code)
