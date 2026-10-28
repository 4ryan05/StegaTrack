"""Fake 'print it, then photograph it' so the decoder can be tested without a printer.

Presets
  scan  : flat 300 dpi scan, ink spread, paper noise
  good  : handheld phone photo, ~12 MP, slight tilt, uneven light, JPEG
  hard  : ~8 MP, stronger tilt and blur, lens distortion, lower JPEG quality
  whatsapp: good photo, then shrunk to 1600 px and recompressed at JPEG 70
  extreme: ~3 MP (page at ~140 dpi), heavy blur, JPEG 60
"""

import argparse

import cv2
import numpy as np

PRESETS = {
    "scan": dict(blur=1.0, tilt=0.0, rot=0.5, long_side=None, light=0.05,
                 noise=3, jpeg=95, lens=0.0),
    "good": dict(blur=1.2, tilt=0.04, rot=3.0, long_side=4000, light=0.25,
                 noise=4, jpeg=88, lens=0.02),
    "hard": dict(blur=1.6, tilt=0.08, rot=6.0, long_side=3264, light=0.4,
                 noise=6, jpeg=75, lens=0.05),
    "whatsapp": dict(blur=1.2, tilt=0.05, rot=4.0, long_side=1600, light=0.3,
                     noise=4, jpeg=70, lens=0.02),
    "extreme": dict(blur=2.0, tilt=0.10, rot=8.0, long_side=2000, light=0.5,
                    noise=8, jpeg=60, lens=0.06),
}


def simulate(img, preset, seed=0):
    p = PRESETS[preset]
    rng = np.random.default_rng(seed)
    g = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    g = g.astype(np.float32)

    # print: ink spreads, ink is not pure black, paper is not pure white
    g = cv2.GaussianBlur(g, (0, 0), p["blur"])
    g = 30 + g * (225 / 255)
    tex = cv2.GaussianBlur(rng.normal(0, 1, g.shape).astype(np.float32), (0, 0), 6)
    g += tex * 6 + rng.normal(0, 2, g.shape)

    # camera geometry: place page on a desk with perspective + rotation
    h, w = g.shape
    pad = int(0.12 * max(h, w))
    canvas = np.full((h + 2 * pad, w + 2 * pad), 60, np.float32)
    canvas[pad:pad + h, pad:pad + w] = g
    src = np.float32([[pad, pad], [pad + w, pad], [pad + w, pad + h], [pad, pad + h]])
    jit = rng.uniform(-p["tilt"], p["tilt"], (4, 2)) * [w, h]
    c = np.float32([canvas.shape[1] / 2, canvas.shape[0] / 2])
    a = np.deg2rad(rng.uniform(-p["rot"], p["rot"]))
    R = np.float32([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
    dst = ((src + jit - c) @ R.T + c).astype(np.float32)
    M = cv2.getPerspectiveTransform(src, dst)
    out = cv2.warpPerspective(canvas, M, (canvas.shape[1], canvas.shape[0]),
                              flags=cv2.INTER_CUBIC, borderValue=60)

    if p["lens"]:
        H2, W2 = out.shape
        yy, xx = np.mgrid[0:H2, 0:W2].astype(np.float32)
        nx, ny = (xx - W2 / 2) / (W2 / 2), (yy - H2 / 2) / (H2 / 2)
        r2 = nx * nx + ny * ny
        f = 1 + p["lens"] * r2
        out = cv2.remap(out, (nx * f) * W2 / 2 + W2 / 2, (ny * f) * H2 / 2 + H2 / 2,
                        cv2.INTER_CUBIC, borderValue=60)

    if p["long_side"]:
        s = p["long_side"] / max(out.shape)
        out = cv2.resize(out, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)

    # lighting: gradient + vignette
    H2, W2 = out.shape
    yy, xx = np.mgrid[0:H2, 0:W2].astype(np.float32)
    ang = rng.uniform(0, 2 * np.pi)
    grad = (np.cos(ang) * (xx / W2 - .5) + np.sin(ang) * (yy / H2 - .5))
    vig = ((xx / W2 - .5) ** 2 + (yy / H2 - .5) ** 2)
    out = out * (1 - p["light"] * (grad + 0.5)) * (1 - 0.3 * p["light"] * vig)
    out += rng.normal(0, p["noise"], out.shape)
    out = np.clip(out, 0, 255).astype(np.uint8)
    ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, p["jpeg"]])
    return cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("inp")
    ap.add_argument("out")
    ap.add_argument("--preset", choices=PRESETS, default="good")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    img = cv2.imread(a.inp, cv2.IMREAD_UNCHANGED)
    cv2.imwrite(a.out, simulate(img, a.preset, a.seed))
