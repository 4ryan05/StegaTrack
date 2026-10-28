"""Show what marking did to a page: side-by-side page view plus zoomed crops
of moved words (original | marked | amplified difference)."""

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np
import pymupdf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from stegatrack.common import imread, imwrite  # noqa: E402
from stegatrack.exam import load_exam  # noqa: E402


def pdf_page(path, index, dpi):
    with pymupdf.open(path) as doc:
        pix = doc[index].get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
        rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3)
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def label(img, text):
    out = img.copy()
    cv2.putText(out, text, (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 200), 2)
    return out


def zoom_crops(orig, marked, slots, n, zoom):
    rows = []
    rng = np.random.default_rng(0)
    pick = rng.choice(len(slots), min(n, len(slots)), replace=False)
    for k in sorted(pick):
        lb, mb, rb = slots[k]
        x0, y0 = lb[0] - 6, min(lb[1], mb[1], rb[1]) - 6
        x1, y1 = rb[2] + 6, max(lb[3], mb[3], rb[3]) + 6
        a, b = orig[y0:y1, x0:x1], marked[y0:y1, x0:x1]
        diff = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2)
        heat = cv2.applyColorMap(np.clip(diff * 4, 0, 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
        big = [cv2.resize(x, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_NEAREST)
               for x in (a, b, heat)]
        sep = np.full((big[0].shape[0], 12, 3), 255, np.uint8)
        rows.append(np.hstack([big[0], sep, big[1], sep, big[2]]))
    w = max(r.shape[1] for r in rows)
    rows = [np.pad(r, ((0, 14), (0, w - r.shape[1]), (0, 0)), constant_values=255) for r in rows]
    return np.vstack(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exam", required=True)
    ap.add_argument("--pdf", required=True, help="a marked center PDF")
    ap.add_argument("--page", type=int, default=1)
    ap.add_argument("--out", required=True, help="output prefix")
    ap.add_argument("--crops", type=int, default=6)
    ap.add_argument("--zoom", type=int, default=4)
    a = ap.parse_args()

    exam = load_exam(a.exam)
    page = exam["pages"][a.page - 1]
    orig = imread(exam["dir"] / page["image"])
    marked = pdf_page(a.pdf, a.page - 1, exam["dpi"])
    side = np.hstack([label(orig, "ORIGINAL"), np.full((orig.shape[0], 30, 3), 128, np.uint8),
                      label(marked, "MARKED")])
    imwrite(f"{a.out}_page.png", cv2.resize(side, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA))
    imwrite(f"{a.out}_zoom.png", zoom_crops(orig, marked, page["slots"], a.crops, a.zoom))

    diff = np.abs(orig.astype(np.int16) - marked.astype(np.int16)).max(axis=2)
    moved = np.zeros(diff.shape, bool)
    for _, (x0, y0, x1, y1), _ in page["slots"]:
        d = exam["shift"]
        moved[y0 - 2:y1 + 2, x0 - d - 3:x1 + d + 3] = True  # area exam._move_word touches
    print(f"changed pixels inside moved-word boxes: {(diff[moved] > 8).sum()}, "
          f"outside them: {(diff[~moved] > 8).sum()}")


if __name__ == "__main__":
    main()
