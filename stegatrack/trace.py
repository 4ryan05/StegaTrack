"""Trace a leaked photo back to the center whose copy it shows.

For each photo: recognise which exam page it shows, align it to that page,
and measure every visible middle word's shift relative to its neighbours
(soft value ~ +1 right, ~ -1 left, ~ 0 unmarked). Then score each center:

    z_c = sum_i s_i * b_c,i / sqrt(sum_i s_i^2)

where b_c is that center's +-1 pattern. For a wrong center the pattern is
independent random signs, so z_c is mean 0, variance 1 no matter how noisy
the photo is. The true center scores about sqrt(slots read). Multiplying the
one-sided tail by the number of centers gives a conservative chance that a
score this high happened to an innocent center.
"""

import math

import cv2
import numpy as np

from .common import imread
from .exam import FEATURE_COUNT, FEATURE_WORK, LockedError, exam_pattern, is_locked, load_exam
from .layout import to_gray

MATCH_P = 1e-6        # family-wise false-accusation probability for MATCH
INCONCLUSIVE_P = 1e-2
# Every marked word sits exactly +-1 shift from its neighbours' midpoint. A
# reading this far out (>= 1.6 shifts, i.e. >= 3.2 px at the 2 px default) is a
# movement we never made; many of them mean the page was altered after printing.
TAMPER_ABS = 1.6
TAMPER_MIN_WORDS = 8
TAMPER_FRACTION = 0.10


# -------------------------------------------------------------- alignment

def _photo_features(gray, scale):
    small = cv2.resize(gray, None, fx=scale, fy=scale,
                       interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    kp, des = cv2.SIFT_create(nfeatures=2 * FEATURE_COUNT).detectAndCompute(small, None)
    if des is None:
        return np.zeros((0, 2), np.float32), None
    return np.float32([k.pt for k in kp]) / scale, des


_flann = cv2.FlannBasedMatcher({"algorithm": 1, "trees": 4}, {"checks": 64})


def _plausible(H, shape):
    """Photo maps to a convex, non-mirrored, non-collapsed quadrilateral."""
    h, w = shape
    c = cv2.perspectiveTransform(np.float32([[[0, 0], [w, 0], [w, h], [0, h]]]), H)[0]
    if not cv2.isContourConvex(c.reshape(-1, 1, 2)):
        return False
    # at least ~200x200 page pixels: anything smaller is a collapsed fit
    return abs(cv2.contourArea(c)) > 4e4


def _homographies(p_pts, p_des, o_pts, o_des, shape, ratio=0.8, tries=8, keep=2):
    """Candidate photo->page homographies as (H, inliers).

    Repeated text produces many false matches, and a robust fit sometimes
    locks onto a wrong, degenerate geometry with more inliers than the right
    one. So several seeded fits are returned and verified by the caller.
    """
    if p_des is None or len(p_des) < 10:
        return []
    knn = _flann.knnMatch(p_des, o_des, k=2)
    good = [m for m, n in (x for x in knn if len(x) == 2) if m.distance < ratio * n.distance]
    if len(good) < 25:
        return []
    src = p_pts[[m.queryIdx for m in good]]
    dst = o_pts[[m.trainIdx for m in good]]
    out = []
    for seed in range(tries):
        cv2.setRNGSeed(seed)
        H, inl = cv2.findHomography(src, dst, cv2.USAC_MAGSAC, 5.0, maxIters=20000)
        if H is not None and _plausible(H, shape):
            if not any(np.allclose(H, G, atol=1e-3) for G, _ in out):
                out.append((H, int(inl.sum())))
                if len(out) >= keep:
                    break
    return out


def _local_scale(H, x, y):
    """Page pixels per photo pixel around photo point (x, y)."""
    p = np.float32([[[x, y], [x + 1, y], [x, y + 1]]])
    q = cv2.perspectiveTransform(p, H)[0]
    (ax, ay), (bx, by) = q[1] - q[0], q[2] - q[0]
    return math.sqrt(abs(ax * by - ay * bx))


def _overlap_score(photo_gray, page_img, H, s=0.25, tile=24):
    """How well the photo, warped onto the page, matches the page's text.

    Correlates small tiles that contain text on the page and returns the 75th
    percentile, so desk, fingers or lighting in part of the photo don't count
    against the right page, while a wrong page scores low everywhere.
    """
    S = np.diag([s, s, 1.0])
    h, w = int(page_img.shape[0] * s), int(page_img.shape[1] * s)
    small = cv2.resize(page_img, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32)
    warped = cv2.warpPerspective(photo_gray, S @ H, (w, h), flags=cv2.INTER_AREA).astype(np.float32)
    cover = cv2.warpPerspective(np.full(photo_gray.shape, 255, np.uint8), S @ H, (w, h),
                                flags=cv2.INTER_NEAREST) > 0
    scores = []
    for y in range(0, h - tile + 1, tile):
        for x in range(0, w - tile + 1, tile):
            if not cover[y:y + tile, x:x + tile].all():
                continue
            b = small[y:y + tile, x:x + tile]
            if b.std() < 15:  # no text here
                continue
            a = warped[y:y + tile, x:x + tile]
            a, b = a - a.mean(), b - b.mean()
            den = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
            scores.append(float((a * b).sum()) / den if den > 0 else 0.0)
    if len(scores) < 4:
        return -1.0
    return float(np.percentile(scores, 75))


def find_page(photo_gray, pages, min_inliers=40, min_overlap=0.3):
    """Return (page index, homography photo->page, inliers) or (None, None, inliers).

    Exam pages repeat words and layout, so feature matches alone can pick the
    wrong page. Each candidate is therefore checked by overlaying the photo
    on it and the best pixel-level agreement wins.
    """
    h, w = photo_gray.shape
    page_scale = FEATURE_WORK / max(max(p["shape"]) for p in pages)
    # (page index, H, inliers) from every detection scale; a wrong alignment
    # can collect more matches than the right one, so all are verified below
    cands = []
    tried = set()
    scale = min(1.5, FEATURE_WORK / max(h, w))
    for _ in range(2):  # second pass re-detects at a scale matching the page
        tried.add(round(scale, 3))
        pts, des = _photo_features(photo_gray, scale)
        for i, page in enumerate(pages):
            for H, n in _homographies(pts, des, page["pts"], page["des"], (h, w)):
                if n >= min_inliers:
                    cands.append((i, H, n))
        if not cands:
            break
        top = max(cands, key=lambda c: c[2])[1]
        # text in the photo should appear at the same size as on the page
        want = float(np.clip(page_scale * _local_scale(top, w / 2, h / 2), 0.1, 2.0))
        if 0.7 < want / scale < 1.4 or round(want, 3) in tried:
            break
        scale = want
    best, best_score = (None, None, 0), min_overlap
    for i, H, n in sorted(cands, key=lambda c: -c[2])[:12]:
        score = _overlap_score(photo_gray, pages[i]["image"], H)
        if score > best_score:
            best, best_score = (i, H, n), score
    return best


def _flatten(gray, ch):
    """Remove uneven lighting: divide by a local estimate of paper brightness."""
    k = max(15, int(3 * ch) | 1)
    bg = cv2.dilate(gray, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    bg = cv2.GaussianBlur(bg, (0, 0), k / 2)
    out = gray.astype(np.float32) / np.maximum(bg.astype(np.float32), 1) * 255
    return np.clip(out, 0, 255)


def _poly_terms(x, y, deg):
    return np.stack([x ** i * y ** j for i in range(deg + 1)
                     for j in range(deg + 1 - i)], axis=1)


def refine(P, O, mask, block=192, step=160, search=48):
    """Undo what a homography can't model (lens distortion, paper curl).

    Matches a grid of text blocks, fits a smooth displacement field to their
    offsets (cubic, or affine for small crops) and remaps P onto O.
    """
    h, w = O.shape
    pts, offs = [], []
    for y in range(search, h - block - search, step):
        for x in range(search, w - block - search, step):
            if not mask[y - search, x - search] or not mask[y + block + search - 1, x + block + search - 1] \
                    or not mask[y - search, x + block + search - 1] or not mask[y + block + search - 1, x - search]:
                continue
            tpl = O[y:y + block, x:x + block]
            if tpl.std() < 20:  # blank paper, nothing to match
                continue
            win = P[y - search:y + block + search, x - search:x + block + search]
            res = cv2.matchTemplate(win, tpl, cv2.TM_CCOEFF_NORMED)
            _, score, _, (px, py) = cv2.minMaxLoc(res)
            if score > 0.5:
                pts.append((x + block / 2, y + block / 2))
                offs.append((px - search, py - search))
    if len(pts) < 8:
        return P, len(pts)
    deg = 3 if len(pts) >= 40 else 1
    pts, offs = np.array(pts, np.float64), np.array(offs, np.float64)
    A = _poly_terms(pts[:, 0] / w, pts[:, 1] / h, deg)
    keep = np.ones(len(pts), bool)
    for _ in range(4):  # least squares with outlier rejection
        cx, *_ = np.linalg.lstsq(A[keep], offs[keep, 0], rcond=None)
        cy, *_ = np.linalg.lstsq(A[keep], offs[keep, 1], rcond=None)
        err = np.hypot(A @ cx - offs[:, 0], A @ cy - offs[:, 1])
        keep = err < max(2.0, 3 * np.median(err[keep]))
    cs = 16  # evaluate the field on a coarse grid, then upsample
    sy, sx = np.mgrid[0:h:cs, 0:w:cs].astype(np.float64)
    T = _poly_terms((sx / w).ravel(), (sy / h).ravel(), deg)
    fx = cv2.resize((T @ cx).reshape(sx.shape).astype(np.float32), (w, h))
    fy = cv2.resize((T @ cy).reshape(sy.shape).astype(np.float32), (w, h))
    gy, gx = np.mgrid[0:h, 0:w].astype(np.float32)
    return cv2.remap(P, gx + fx, gy + fy, cv2.INTER_CUBIC, borderValue=255), int(keep.sum())


# ------------------------------------------------------------ measurement

def _locate(photo, orig, box, sx, sy, pad=3):
    """Offset (dx, dy) of a word in the photo relative to the original, and score."""
    x0, y0, x1, y1 = box
    h, w = orig.shape
    ta, tb, la, lb = y0 - pad, y1 + pad, x0 - pad, x1 + pad
    if la - sx < 0 or ta - sy < 0 or lb + sx > w or tb + sy > h:
        return None
    tpl = orig[ta:tb, la:lb]
    win = photo[ta - sy:tb + sy, la - sx:lb + sx]
    res = cv2.matchTemplate(win, tpl, cv2.TM_CCOEFF_NORMED)
    _, score, _, (px, py) = cv2.minMaxLoc(res)

    def sub(a, b, c):
        den = a - 2 * b + c
        return 0.0 if abs(den) < 1e-9 else 0.5 * (a - c) / den

    fx = sub(*res[py, px - 1:px + 2]) if 0 < px < res.shape[1] - 1 else 0.0
    fy = sub(*res[py - 1:py + 2, px]) if 0 < py < res.shape[0] - 1 else 0.0
    return px + fx - sx, py + fy - sy, float(score)


def measure(photo_gray, page, H, shift, min_score=0.5):
    """Soft shift value for every slot visible in the photo: (slot ids, values)."""
    O8 = page["image"]
    h, w = O8.shape
    ch = page["char_height"]
    warped = cv2.warpPerspective(photo_gray, H, (w, h), flags=cv2.INTER_CUBIC, borderValue=255)
    cover = cv2.warpPerspective(np.full(photo_gray.shape, 255, np.uint8), H, (w, h),
                                flags=cv2.INTER_NEAREST, borderValue=0)
    cover = cv2.erode(cover, np.ones((25, 25), np.uint8)) > 0

    sig = max(0.8, 0.05 * ch)
    P = cv2.GaussianBlur(_flatten(warped, ch), (0, 0), sig)
    O = cv2.GaussianBlur(O8.astype(np.float32), (0, 0), sig)
    P, n_blocks = refine(P, O, cover)

    sx, sy = shift + 6, 6
    ids, vals = [], []
    for i, (lb, mb, rb) in enumerate(page["slots"]):
        if not (cover[lb[1], lb[0]] and cover[rb[3] - 1, rb[2] - 1]
                and cover[lb[3] - 1, lb[0]] and cover[rb[1], rb[2] - 1]):
            continue
        loc = [_locate(P, O, b, sx, sy) for b in (lb, mb, rb)]
        if any(l is None or l[2] < min_score for l in loc):
            continue
        dl, dm, dr = loc[0][0], loc[1][0], loc[2][0]
        ids.append(i)
        vals.append(np.clip((dm - (dl + dr) / 2) / shift, -2, 2))
    return np.array(ids, np.int64), np.array(vals, np.float64), n_blocks


# ---------------------------------------------------------------- scoring

def _log10_tail(z):
    """log10 P(N(0,1) > z), accurate far into the tail."""
    if z < 30:
        return math.log10(max(0.5 * math.erfc(z / math.sqrt(2)), 1e-300))
    return (-z * z / 2 - math.log(z * math.sqrt(2 * math.pi))) / math.log(10)


class Patterns:
    """Every center's +-1 pattern for a page, generated once per trace."""

    def __init__(self, exam):
        self.exam, self.cache = exam, {}

    def page(self, p):
        if p not in self.cache:
            n = len(self.exam["pages"][p]["slots"])
            self.cache[p] = np.stack([exam_pattern(self.exam, p, c, n)
                                      for c in range(len(self.exam["centers"]))])
        return self.cache[p]


def score_centers(patterns, readings):
    """readings: list of (page index, slot ids, soft values) -> z per center."""
    num = np.zeros(len(patterns.exam["centers"]))
    den = 0.0
    for p, ids, vals in readings:
        if len(ids) == 0:
            continue
        num += patterns.page(p)[:, ids].astype(np.float64) @ vals
        den += vals @ vals
    return num / math.sqrt(den) if den > 0 else num


def evidence_groups(exam, readings):
    """All readings together, plus each photo and each half page on its own.

    A copy assembled from two centers' papers (whole pages, or a page cut and
    pasted) scores weakly on the combined evidence for each center but
    strongly within the part that came from each one.
    """
    groups = [("all photos", readings)]
    if len(readings) > 1:
        groups += [(f"photo {k + 1}", [r]) for k, r in enumerate(readings)]
    for k, (p, ids, vals) in enumerate(readings):
        if len(ids) < 40:
            continue
        ys = np.array([exam["pages"][p]["slots"][i][1][1] for i in ids])
        top = ys < np.median(ys)
        groups += [(f"photo {k + 1} upper half", [(p, ids[top], vals[top])]),
                   (f"photo {k + 1} lower half", [(p, ids[~top], vals[~top])])]
    return groups


def verdict(exam, groups, top=5):
    """groups: list of (label, z per center)."""
    n = len(exam["centers"])
    Z = np.stack([z for _, z in groups])
    best_g = Z.argmax(axis=0)
    zbest = Z.max(axis=0)
    log_tests = math.log10(n * len(groups))  # Bonferroni over centers and groups
    z_all = Z[0]

    def entry(c):
        lp = min(0.0, _log10_tail(zbest[c]) + log_tests)
        return {"code": exam["centers"][c]["code"], "name": exam["centers"][c]["name"],
                "z": round(float(zbest[c]), 2), "evidence": groups[best_g[c]][0],
                "log10_false_alarm": round(lp, 1)}

    order = np.argsort(-zbest)
    ranking = [entry(c) for c in order[:top]]
    matched = [entry(c) for c in order
               if _log10_tail(zbest[c]) + log_tests <= math.log10(MATCH_P)]
    if len(matched) == 1:
        status = "MATCH"
    elif len(matched) > 1:
        status = "MULTIPLE_MATCHES"  # pages from several copies combined
    elif ranking and ranking[0]["log10_false_alarm"] <= math.log10(INCONCLUSIVE_P):
        status = "INCONCLUSIVE"
    else:
        status = "NO_MATCH"
    o = np.argsort(-z_all)
    margin = float(z_all[o[0]] - z_all[o[1]]) if n > 1 else float(z_all[o[0]])
    return {"status": status, "matched": matched, "ranking": ranking,
            "margin_z": round(margin, 2)}


# ------------------------------------------------------------------ trace

def _load_pages(exam):
    pages = []
    for page in exam["pages"]:
        f = np.load(exam["dir"] / page["features"])
        img = to_gray(imread(exam["dir"] / page["image"]))
        pages.append({"pts": f["pts"], "des": f["des"].astype(np.float32), "shape": img.shape,
                      "image": img, "slots": page["slots"], "char_height": page["char_height"]})
    return pages


def tamper_check(readings):
    """Signs that a marked page was altered after printing.

    A genuine marked word reads close to +-1. Readings of 1.6 or more are
    movements the embedder never makes (somebody moved words further), and a
    page whose clean words read +-1 while many others read ~0 had shifts
    undone. An unmarked original reads ~0 everywhere and is not flagged.
    """
    vals = np.concatenate([v for _, _, v in readings]) if readings else np.zeros(0)
    a = np.abs(vals)
    n = int(len(a))
    far = int(np.sum(a >= TAMPER_ABS))
    neutral = int(np.sum(a < 0.35))
    marked = int(np.sum((a >= 0.6) & (a <= 1.4)))
    reasons = []
    if far >= TAMPER_MIN_WORDS and far >= TAMPER_FRACTION * n:
        reasons.append(f"{far} words moved by an amount the marking never uses")
    if n and marked >= 0.4 * n and neutral >= TAMPER_MIN_WORDS and neutral >= 0.2 * n:
        reasons.append(f"{neutral} marked-looking words were moved back to neutral")
    return {"words": n, "far": far, "neutral": neutral, "suspected": bool(reasons),
            "reasons": reasons}


def read_photos(exam, photo_paths, log=print):
    """Recognise, align and measure each photo. Needs no key, so a locked
    exam can still tell whether a photo shows one of its pages."""
    pages = _load_pages(exam)
    readings, photos = [], []
    for path in photo_paths:
        gray = to_gray(imread(path))
        p, H, inliers = find_page(gray, pages)
        if p is None:
            photos.append({"photo": str(path), "page": None,
                           "error": "could not recognise an exam page", "inliers": inliers})
            log(f"{path}: no exam page recognised")
            continue
        ids, vals, blocks = measure(gray, pages[p], H, exam["shift"])
        readings.append((p, ids, vals))
        info = {"photo": str(path), "page": p + 1, "inliers": inliers,
                "slots_read": int(len(ids)), "slots_on_page": len(pages[p]["slots"]),
                "signal": round(float(np.mean(np.abs(vals))), 3) if len(vals) else 0.0}
        photos.append(info)
        log(f"{path}: page {p + 1}, {len(ids)} of {len(pages[p]['slots'])} word slots read")
    return readings, photos


def score(exam, readings, photos):
    if readings and is_locked(exam):
        raise LockedError("this exam key is sealed: give its passphrase")
    patterns = Patterns(exam)
    groups = [(label, score_centers(patterns, rs)) for label, rs in evidence_groups(exam, readings)]
    result = verdict(exam, groups)
    result["photos"] = photos
    result["slots_read"] = int(sum(len(r[1]) for r in readings))
    result["tamper"] = tamper_check(readings)
    return result


def trace(exam_dir, photo_paths, log=print, passphrase=None, key=None):
    exam = load_exam(exam_dir, passphrase, key)
    readings, photos = read_photos(exam, photo_paths, log)
    return score(exam, readings, photos)
