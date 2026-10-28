"""Find words on a clean page image and pick the ones that can carry bits.

A slot is a word triple (L, M, R) on one text line. The middle word M is
shifted left or right by `shift` pixels to encode a bit; L and R stay put
and act as local references, so the decoder only needs relative positions.
"""

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class Word:
    x0: int
    y0: int
    x1: int  # exclusive
    y1: int  # exclusive
    label: int

    @property
    def box(self):
        return [self.x0, self.y0, self.x1, self.y1]


def to_gray(img):
    if img.ndim == 2:
        return img
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def ink_mask(gray):
    _, ink = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    return ink.astype(np.uint8)


def char_height(ink):
    """Median height of glyph-sized connected components."""
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    h = stats[1:, cv2.CC_STAT_HEIGHT]
    area = stats[1:, cv2.CC_STAT_AREA]
    h = h[(h >= 4) & (area >= 6)]
    if len(h) == 0:
        raise ValueError("no text found on page")
    return float(np.median(h))


def find_words(gray):
    """Return (words, label image, ink mask, char height)."""
    ink = ink_mask(gray)
    ch = char_height(ink)
    kw = max(3, int(round(0.3 * ch)))
    kh = max(3, int(round(0.25 * ch)))
    merged = cv2.dilate(ink, np.ones((kh, kw), np.uint8))
    n, lab = cv2.connectedComponents(merged, connectivity=8)

    # Bounding box of the actual ink (not the dilated blob) for each word.
    ys, xs = np.nonzero(ink)
    ls = lab[ys, xs]
    x0 = np.full(n, 1 << 30); y0 = np.full(n, 1 << 30)
    x1 = np.full(n, -1); y1 = np.full(n, -1)
    np.minimum.at(x0, ls, xs); np.minimum.at(y0, ls, ys)
    np.maximum.at(x1, ls, xs); np.maximum.at(y1, ls, ys)

    words = []
    for i in range(1, n):
        if x1[i] < 0:
            continue
        w = Word(int(x0[i]), int(y0[i]), int(x1[i]) + 1, int(y1[i]) + 1, i)
        bw, bh = w.x1 - w.x0, w.y1 - w.y0
        if not (0.6 * ch <= bh <= 2.5 * ch):
            continue
        if not (0.5 * ch <= bw <= 40 * ch):
            continue
        words.append(w)
    return words, lab, ink, ch


def group_lines(words, ch):
    """Group words into text lines, then split lines at column gutters."""
    lines = []  # each: [top, bottom, [words]]
    for w in sorted(words, key=lambda w: (w.y0, w.x0)):
        best = None
        for ln in reversed(lines[-60:]):
            top, bot = ln[0], ln[1]
            ov = min(bot, w.y1) - max(top, w.y0)
            if ov > 0.5 * min(bot - top, w.y1 - w.y0):
                best = ln
                break
        if best is None:
            lines.append([w.y0, w.y1, [w]])
        else:
            best[2].append(w)

    runs = []
    for _, _, ws in lines:
        ws.sort(key=lambda w: w.x0)
        run = [ws[0]]
        for a, b in zip(ws, ws[1:]):
            gap = b.x0 - a.x1
            if gap <= 0 or gap > 2.5 * ch:
                if len(run) >= 3:
                    runs.append(run)
                run = [b]
            else:
                run.append(b)
        if len(run) >= 3:
            runs.append(run)
    return runs


def _movable(m, left, right, lab, ink, shift):
    """M can move +-shift without touching neighbours or dragging foreign ink."""
    min_gap = shift + 3
    if m.x0 - left.x1 < min_gap or right.x0 - m.x1 < min_gap:
        return False
    h, w = ink.shape
    # must cover the area exam._move_word rewrites (2 px anti-alias halo)
    xa, xb = m.x0 - shift - 3, m.x1 + shift + 3
    ya, yb = m.y0 - 2, m.y1 + 2
    if xa < 0 or ya < 0 or xb > w or yb > h:
        return False
    region = ink[ya:yb, xa:xb].astype(bool)
    own = region & (lab[ya:yb, xa:xb] == m.label)
    return not (region & ~own).any()


def find_slots(gray, shift):
    """Return (slots, char height). Each slot is [Lbox, Mbox, Rbox]."""
    words, lab, ink, ch = find_words(gray)
    slots = []
    for run in group_lines(words, ch):
        for i in range(1, len(run) - 1, 2):
            left, m, right = run[i - 1], run[i], run[i + 1]
            if _movable(m, left, right, lab, ink, shift):
                slots.append([left.box, m.box, right.box])
    return slots, ch
