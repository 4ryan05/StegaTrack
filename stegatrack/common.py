"""Shared helpers: image I/O and the per-center shift pattern."""

from pathlib import Path

import cv2
import numpy as np


def imread(path, flags=cv2.IMREAD_COLOR):
    img = cv2.imdecode(np.fromfile(str(path), np.uint8), flags)
    if img is None:
        raise ValueError(f"cannot read image: {path}")
    return img


def imwrite(path, img, params=()):
    ext = Path(path).suffix or ".png"
    ok, buf = cv2.imencode(ext, img, list(params))
    if not ok:
        raise ValueError(f"cannot write image: {path}")
    buf.tofile(str(path))


def pattern(seed, page, center, n):
    """+1 (shift right) / -1 (shift left) for each slot of a page, per center.

    Every center gets an independent random pattern, so a wrong center's
    pattern is uncorrelated with what the photo shows. That makes the match
    score's false-alarm rate exact and computable (see trace.py).
    """
    bits = np.random.default_rng([seed, page, center]).integers(0, 2, n)
    return (bits * 2 - 1).astype(np.int8)
