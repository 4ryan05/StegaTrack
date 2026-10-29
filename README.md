# StegaTrack

Trace a leaked photo of an exam paper back to the **center** whose copy it was.

The publisher prints a slightly different copy for every center. In each
copy, selected words are moved about 0.17 mm left or right in a pattern unique
to that center. Nobody can see it, but a photo of even part of a page shows
which pattern it carries.

## Getting started

### Requirements

- **Python 3.12 or newer** (the pinned numpy 2.5 needs it), from python.org
- **Git**, to download the code
- Windows, macOS or Linux; a normal laptop CPU is enough (no GPU)
- About 1 GB of free disk space for the libraries

### Install (once)

```bash
git clone https://github.com/4ryan05/StegaTrack.git
cd StegaTrack
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt -r webapp/requirements.txt
```

On macOS or Linux, use `.venv/bin/python` instead of `.venv/Scripts/python`.

### Run the website

```bash
.venv/Scripts/python -m webapp.server
```

Then open **http://localhost:5000** in a browser. The first visit asks you to
create the admin account; the admin then adds issuers and investigators.
Keep the terminal open while using the site; press Ctrl+C to stop it.

Upload a question paper, type one message per copy (e.g. a centre name) and
download the marked PDFs. **Decode** takes an encoded PDF or photos of a
printed copy, finds the paper and copy by itself, and shows the message. A
camera simulator can also "photograph" a copy for a leak demo. Each message
is kept in the sealed exam key against its copy's pattern; decoding finds the
pattern and returns the message.

Everything stays on your own computer: accounts, papers, exam keys and signed
reports are stored in `webapp/data/`, which is never uploaded to GitHub.
Keep that folder private and backed up.

### Demo mode (presentations)

```bash
# Windows PowerShell
$env:STEGATRACK_DEMO="1"; .venv/Scripts/python -m webapp.server
# macOS / Linux
STEGATRACK_DEMO=1 .venv/bin/python -m webapp.server
```

Skips sign-in and makes passphrases optional, with a banner saying so.
Never use demo mode for a real exam.

### Hosting online

The `Dockerfile` runs the site with gunicorn on `$PORT` (default 7860), e.g.
as a Hugging Face Space (Docker SDK) or on Render. Anyone who reaches the site
sees the sign-in page; the first visitor creates the admin account, so create
it yourself straight after deploying. Use the host's HTTPS address. Hosted
storage is usually wiped on restart; set `STEGATRACK_DATA` to a persistent
disk if the host offers one. Decoding a 3-page PDF peaks at about 0.9 GB of
RAM, so 512 MB free tiers (e.g. Render free) are too small; a free Hugging
Face CPU Space is enough. For a real exam, an offline computer is safer.

## Workflow

The same steps from the command line:

```bash
# 1. once per exam: analyse the paper (keep the output folder private)
.venv/Scripts/python -m stegatrack prepare exam.pdf --centers centers.csv --out exam_key --seal

# 2. one marked PDF per center -> print each at 100% scale
.venv/Scripts/python -m stegatrack embed --exam exam_key --out to_print

# 3. a leak appears: trace it (several photos of the same copy can be given together)
.venv/Scripts/python -m stegatrack trace --exam exam_key leak1.jpg leak2.jpg
```

`centers.csv` has one `code,name` per line (a header row is fine). You can
also pass a number, e.g. `--centers 500`, to get codes C0001…C0500.

Example output:

```
VERDICT: MATCH   (47 word slots read)
  -> C0007   z=6.85  chance an innocent center scores this high: 1e-7
  margin over next center: 3.77 z
```

| Verdict | Meaning |
|---|---|
| `MATCH` | One center, with under a 1-in-a-million chance of being wrong (accounting for all centers). |
| `MULTIPLE_MATCHES` | Two or more centers each clearly match: the leak combines copies (whole pages or cut-and-pasted parts). |
| `INCONCLUSIVE` | The top center is suspicious but the evidence is too thin. Get more photos or more of the page. |
| `NO_MATCH` | Not a marked copy, or the photo is unreadable. |

## How it works

- **prepare** renders every page at 300 dpi and finds word triples (left,
  middle, right) on each line. It stores the clean pages, their word slots,
  and image features used to recognise pages in photos.
- **embed** gives every center an independent random left/right pattern per
  page and moves each middle word 2 px accordingly. The output PDF is a
  300 dpi image per page at the original page size.
- **trace**
  1. Recognises which page a photo shows: features first, then a pixel-level
     overlay check, since exam pages repeat words and layout.
  2. Aligns the photo to the page (homography, then a smooth field for lens
     distortion and curl).
  3. Measures each visible middle word against its two neighbours.
  4. Scores every center:
     `z = Σ shift·pattern / √Σ shift²`.

  For a wrong center this score is exactly mean 0, variance 1 however noisy
  the photo is, so the false-accusation chance is computed, not guessed. The
  true center scores about √(words read). Each photo and each half page is
  also scored separately (with the threshold raised to match) to catch copies
  assembled from more than one center.

## How much of a page is needed

From the simulated tests on a question-paper layout (~140 word slots per A4 page):

| Leak | Words read | Result |
|---|---|---|
| Full page (good, hard, WhatsApp-compressed, ~3 MP) | 130–148 | MATCH, z ≈ 12 |
| Half page | 72 | MATCH, z ≈ 8.5 |
| Quarter page | 47 | MATCH, z ≈ 6.9 (also with 5000 centers) |
| One question | 28 | INCONCLUSIVE, z ≈ 5.3 (true center is still top) |
| Three single-question photos | 79 | MATCH, z ≈ 8.8 |
| Unmarked original | — | NO_MATCH |
| Page 1 from center A + page 2 from B | 280 | MULTIPLE_MATCHES (A, B) |
| One page, top half A + bottom half B | 140 | MULTIPLE_MATCHES (A, B) |

Rule of thumb: about 40 readable words are needed for a MATCH with
500–5000 centers.

```bash
.venv/Scripts/python tools/run_tests.py            # runs all 20 scenarios
.venv/Scripts/python tools/run_tests.py --centers 5000
```

## Security

- **Keyed patterns.** Each center's pattern is HMAC-SHA256 output under a
  random 256-bit exam key (`stegatrack/security.py`), so without the key no
  pattern can be predicted or forged. The key is never printed on the paper.
- **Sealed key.** The key is stored encrypted (AES-256-GCM, key derived from a
  passphrase with scrypt): `prepare --seal`, or always in the web app.
- **Signed manifest.** `manifest.json` holds the SHA-256 of every file in the
  exam directory. If a page, the center list or the key is changed, tracing is
  refused (`stegatrack verify --exam exam_key`).
- **Tamper check.** Every trace reports words moved by amounts the marking never
  uses, or marked words moved back to neutral, as "page appears altered".
- **Signed reports (web app).** Each trace produces an Ed25519-signed evidence
  report (PDF with the signed JSON attached). Anyone can check it on the
  "Verify a report" page without signing in.
- **Accounts (web app).** Personal sign-in with scrypt-hashed passwords,
  optional TOTP two-factor codes, lockout after 5 wrong passwords, three roles
  (issuer, investigator, admin) and a hash-chained activity log.

```bash
.venv/Scripts/python -m webapp.server                        # first visit creates the admin
STEGATRACK_DEMO=1 .venv/Scripts/python -m webapp.server      # demo: no sign-in (never for real exams)
```

The site only listens on 127.0.0.1. To serve it on a network, set
`STEGATRACK_HOST` together with `STEGATRACK_TLS_CERT` and `STEGATRACK_TLS_KEY`
(it refuses plain HTTP off localhost).

## Practical notes

- **Keep `exam_key/` secret** and use `--seal`: the key inside is then useless without the passphrase.
- **Print at 100% scale** from the generated PDFs. "Fit to page" is usually
  still fine (alignment handles scale), but test it with your printer.
- **Batch speed:** about 0.12 s per page per center on 12 cores. A 30-page
  paper for 5000 centers is about 5 hours and about 10 MB per center PDF.
- Text is rasterised at 300 dpi in the output PDFs (`--dpi 600` for sharper
  print, at 4× the size).

## Limits

- **Simulated only so far.** Print a few copies on the real printer and
  paper, photograph them and trace them before relying on this.
- **Retyped or handwritten leaks** carry no mark. Pair this with per-center
  question order or wording if that matters.
- **Collusion:** centers comparing their physical copies could find and
  scramble the moved words. Mixed copies are flagged (`MULTIPLE_MATCHES`)
  rather than blamed on one center, but deliberate scrambling is not prevented.
- **Sparse pages** (diagrams, formulas only) have few movable words; `prepare`
  prints the slot count per page.
