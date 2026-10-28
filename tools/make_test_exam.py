"""Write a question-paper style test PDF: header, numbered questions in a
ruled table, four options per question, some formulas and short words."""

import argparse
import random

import pymupdf

TOPICS = """process thread scheduler kernel memory page frame cache register
pipeline instruction compiler parser grammar token automaton language graph
vertex edge tree heap queue stack array pointer function recursion protocol
packet router network transport session database relation index query lock
transaction deadlock semaphore interrupt buffer address virtual physical""".split()
GLUE = """which of the following is are true about the when a given in an for
with each if only then most least correct statement best describes value of
after before during system""".split()
FORMULAS = ["T(n) = 2T(n/2) + n", "f(x) = 3x^2 + 2x - 5", "P(A|B) = 0.25",
            "log2(1024) = 10", "n(n-1)/2 edges", "O(n log n) time"]


def sentence(rng, n):
    w = [rng.choice(TOPICS if rng.random() < 0.4 else GLUE) for _ in range(n)]
    w[0] = w[0].capitalize()
    return " ".join(w)


def make_exam(out, pages=4, seed=3):
    rng = random.Random(seed)
    doc = pymupdf.open()
    q = 1
    for pno in range(pages):
        page = doc.new_page(width=595, height=842)  # A4 in points
        page.insert_text((40, 50), "GATE 2026 Computer Science and Information Technology",
                         fontname="tibo", fontsize=14)
        page.insert_text((40, 68), f"Section: General Aptitude and Core   Page {pno + 1}",
                         fontname="tiro", fontsize=10)
        page.draw_line((40, 78), (555, 78), width=1.2)
        y = 88
        while y < 760:
            text = sentence(rng, rng.randint(25, 55)) + "?"
            if rng.random() < 0.4:
                text += " Consider " + rng.choice(FORMULAS) + " and " + sentence(rng, 10) + "."
            box = pymupdf.Rect(100, y + 6, 550, y + 90)
            h_needed = 14 * (len(text) // 70 + 1)
            box.y1 = y + 6 + h_needed + 4
            page.insert_text((48, y + 16), f"Q.{q}", fontname="tiro", fontsize=11)
            page.insert_textbox(box, text, fontname="tiro", fontsize=11)
            oy = box.y1 + 4
            for k, label in enumerate("ABCD"):
                ox = 100 + (k % 2) * 225
                if k == 2:
                    oy += 16
                page.insert_text((ox, oy + 11), f"({label}) " + sentence(rng, rng.randint(2, 6)),
                                 fontname="tiro", fontsize=11)
            bottom = oy + 22
            if bottom > 800:
                break
            page.draw_rect(pymupdf.Rect(40, y, 555, bottom), width=0.6)
            page.draw_line((90, y), (90, bottom), width=0.6)
            y = bottom
            q += 1
    doc.save(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--pages", type=int, default=4)
    a = ap.parse_args()
    make_exam(a.out, a.pages)
