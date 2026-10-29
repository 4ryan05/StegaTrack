"""End-to-end leak scenarios on a generated question paper.

exam PDF -> prepare (N centers) -> marked copies -> simulated leak photos
(full pages, crops, several photos, mixed copies, unmarked, altered) -> trace.
Also checks the security layer: sealed key, wrong passphrase, manifest.
"""

import argparse
import hashlib
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import pymupdf
import cv2

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from make_test_exam import make_exam  # noqa: E402
from simulate_photo import simulate  # noqa: E402
from stegatrack import exam as ex  # noqa: E402
from stegatrack import security  # noqa: E402
from stegatrack.common import imread, imwrite  # noqa: E402
from stegatrack.trace import trace  # noqa: E402

PASSPHRASE = "correct horse battery staple"


def pdf_pages(path, dpi):
    with pymupdf.open(path) as doc:
        for page in doc:
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
            rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3)
            yield cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def crop(img, y0, y1, x0=0.0, x1=1.0):
    h, w = img.shape[:2]
    return img[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", default=str(ROOT / "test_output" / "exam_run"))
    ap.add_argument("--centers", type=int, default=500)
    ap.add_argument("--shift", type=int, default=2)
    a = ap.parse_args()

    work = Path(a.work)
    work.mkdir(parents=True, exist_ok=True)
    make_exam(str(work / "exam.pdf"), pages=4)
    exam_dir = work / "exam_key"
    if exam_dir.exists():
        shutil.rmtree(exam_dir)
    # a fixed key keeps runs reproducible; the key is still sealed like a real one
    key = hashlib.sha256(b"stegatrack run_tests").digest()
    exam = ex.prepare([work / "exam.pdf"], ex.read_centers(str(a.centers)), exam_dir,
                      shift=a.shift, key=key, passphrase=PASSPHRASE, log=lambda m: None)
    print(f"{len(exam['pages'])} pages, slots per page: "
          f"{[len(p['slots']) for p in exam['pages']]}, {a.centers} centers, shift {a.shift}px\n")

    A, B = "C0007", "C0123"
    ex.embed(exam_dir, work / "pdfs", [A, B], passphrase=PASSPHRASE, log=lambda m: None)
    # read the marked copies back from the PDFs, exactly as they would be printed
    copies = {c: list(pdf_pages(work / "pdfs" / f"{c}.pdf", exam["dpi"])) for c in (A, B)}
    clean = [imread(exam_dir / p["image"]) for p in exam["pages"]]

    def shoot(name, img, preset, seed):
        path = work / f"{name}.jpg"
        imwrite(path, simulate(img, preset, seed))
        return path

    scenarios = []
    for c in (A, B):
        pg = copies[c]
        scenarios += [
            (f"{c} full page, good photo", [shoot(f"{c}_full_good", pg[1], "good", 1)], "MATCH", c),
            (f"{c} full page, hard photo", [shoot(f"{c}_full_hard", pg[2], "hard", 2)], "MATCH", c),
            (f"{c} full page, WhatsApp", [shoot(f"{c}_full_wa", pg[0], "whatsapp", 3)], "MATCH", c),
            (f"{c} full page, extreme", [shoot(f"{c}_full_ext", pg[3], "extreme", 4)], "MATCH", c),
            (f"{c} half page", [shoot(f"{c}_half", crop(pg[2], 0.0, 0.5), "good", 5)], "MATCH", c),
            (f"{c} quarter page", [shoot(f"{c}_quarter", crop(pg[1], 0.5, 0.75), "good", 6)], "MATCH", c),
            (f"{c} one question", [shoot(f"{c}_q1", crop(pg[0], 0.10, 0.27, 0.05, 0.95), "good", 7)],
             None, c),
            (f"{c} three single-question photos",
             [shoot(f"{c}_q1", crop(pg[0], 0.10, 0.27, 0.05, 0.95), "good", 7),
              shoot(f"{c}_q2", crop(pg[1], 0.30, 0.47, 0.05, 0.95), "good", 8),
              shoot(f"{c}_q3", crop(pg[3], 0.55, 0.72, 0.05, 0.95), "good", 9)], "MATCH", c),
        ]
    mixed = np.vstack([crop(copies[A][2], 0, 0.5), crop(copies[B][2], 0.5, 1.0)])
    scenarios += [
        ("unmarked original, full page", [shoot("clean_full", clean[1], "good", 10)], "NO_MATCH", None),
        ("unmarked original, half page", [shoot("clean_half", crop(clean[2], 0, 0.5), "good", 11)],
         "NO_MATCH", None),
        (f"page 1 from {A} + page 2 from {B}",
         [shoot("mix_a", copies[A][0], "good", 12), shoot("mix_b", copies[B][1], "good", 13)],
         "MULTIPLE_MATCHES", {A, B}),
        (f"one page spliced: top {A}, bottom {B}", [shoot("splice", mixed, "good", 14)],
         "MULTIPLE_MATCHES", {A, B}),
        (f"{A} page altered after printing", [shoot("altered", altered(copies[A][1], exam, 1),
                                                    "good", 15)], "TAMPERED", A),
    ]

    passed = total = 0
    for name, photos, want, who in scenarios:
        t = time.time()
        r = trace(exam_dir, photos, log=lambda m: None, passphrase=PASSPHRASE)
        got = {m["code"] for m in r["matched"]}
        flagged = r["tamper"]["suspected"]
        if want is None:  # report only: shows how much a single question gives
            ok = r["status"] in ("MATCH", "INCONCLUSIVE") and got <= {who}
        elif want == "MATCH":
            ok = r["status"] == "MATCH" and got == {who}
        elif want == "MULTIPLE_MATCHES":
            ok = r["status"] == want and got == who
        elif want == "TAMPERED":
            ok = flagged and got <= {who}  # flagged, and nobody else accused
        else:
            ok = r["status"] == want
        ok = ok and (flagged == (want == "TAMPERED"))
        passed += ok
        total += 1
        top = r["ranking"][0]
        print(f"{'PASS' if ok else 'FAIL'}  {name:<38} {r['status']:<16} "
              f"best={top['code']} z={top['z']:>6} margin={r['margin_z']:>5}  "
              f"slots={r['slots_read']:<4} {'tamper ' if flagged else ''}{time.time() - t:4.1f}s")

    for name, ok in security_checks(exam_dir, work, scenarios[0][1]):
        passed += ok
        total += 1
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print(f"\n{passed}/{total} scenarios as expected")
    return 0 if passed == total else 1


def altered(img, exam, page, every=3, by=6):
    """A marked page where someone moved every third word a further +-6 px."""
    out = img.copy()
    rng = np.random.default_rng(0)
    for (_, box, _) in exam["pages"][page]["slots"][::every]:
        ex._move_word(out, box, by * int(rng.choice([-1, 1])), by + exam["shift"])
    return out


def security_checks(exam_dir, work, photos):
    """Sealed key, wrong passphrase, locked tracing, and the file manifest."""
    checks = []
    checks.append(("exam key is stored sealed, not in plain text",
                   security.is_sealed(exam_dir) and not (exam_dir / security.PLAIN).exists()))
    try:
        ex.load_exam(exam_dir, "wrong passphrase")
        checks.append(("wrong passphrase is rejected", False))
    except security.IntegrityError:
        checks.append(("wrong passphrase is rejected", True))
    try:
        trace(exam_dir, photos, log=lambda m: None)
        checks.append(("tracing without the passphrase is refused", False))
    except security.LockedError:
        checks.append(("tracing without the passphrase is refused", True))
    checks.append(("manifest matches the untouched exam dir",
                   security.check_manifest(exam_dir)[0] == "unsigned"))
    copy = work / "exam_key_tampered"
    if copy.exists():
        shutil.rmtree(copy)
    shutil.copytree(exam_dir, copy)
    exam_json = copy / "exam.json"
    exam_json.write_text(exam_json.read_text(encoding="utf-8").replace("C0007", "C9999"),
                         encoding="utf-8")
    state, problems = security.check_manifest(copy)
    checks.append(("an edited center list is detected", state == "failed"
                   and any("exam.json" in p for p in problems)))
    return checks


if __name__ == "__main__":
    sys.exit(main())
