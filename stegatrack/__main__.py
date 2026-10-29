import argparse
import getpass
import json
import os
import sys

from . import exam, security, trace


def _passphrase(env_name, exam_dir=None, confirm=False):
    """Passphrase from an environment variable, or typed at a hidden prompt.

    Never taken as a command-line argument: those end up in shell history
    and process listings.
    """
    if env_name:
        value = os.environ.get(env_name)
        if not value:
            raise SystemExit(f"environment variable {env_name} is empty")
        return value
    if exam_dir is not None and not security.is_sealed(exam_dir):
        return None
    if not sys.stdin.isatty():
        raise SystemExit("this exam key is sealed: set --passphrase-env")
    value = getpass.getpass("Exam key passphrase: ")
    if confirm and getpass.getpass("Repeat passphrase: ") != value:
        raise SystemExit("passphrases do not match")
    return value


def main(argv=None):
    ap = argparse.ArgumentParser(prog="stegatrack")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare", help="analyse the exam paper once, write a private exam dir")
    p.add_argument("sources", nargs="+", help="exam PDF(s) and/or page images, in order")
    p.add_argument("--centers", required=True,
                   help="CSV/text file with 'code,name' per line, or a number of centers")
    p.add_argument("--out", required=True, help="exam directory to create (keep private)")
    p.add_argument("--dpi", type=int, default=300)
    p.add_argument("--shift", type=int, default=2, help="word shift in pixels at --dpi")
    p.add_argument("--seal", action="store_true",
                   help="encrypt the exam key with a passphrase (prompted, or --passphrase-env)")
    p.add_argument("--passphrase-env", help="read the passphrase from this environment variable")

    e = sub.add_parser("embed", help="write one marked PDF per center")
    e.add_argument("--exam", required=True)
    e.add_argument("--out", required=True, help="directory for <center>.pdf files")
    e.add_argument("--center", action="append", help="only these center codes (repeatable)")
    e.add_argument("--workers", type=int, default=os.cpu_count() or 1,
                   help="parallel processes (default: all CPU cores)")
    e.add_argument("--passphrase-env", help="read the passphrase from this environment variable")

    t = sub.add_parser("trace", help="find which center a leaked photo came from")
    t.add_argument("--exam", required=True)
    t.add_argument("photos", nargs="+", help="one or more photos of the same leaked copy")
    t.add_argument("--json", action="store_true", help="print the full result as JSON")
    t.add_argument("--passphrase-env", help="read the passphrase from this environment variable")

    v = sub.add_parser("verify", help="check that no file in an exam dir was changed")
    v.add_argument("--exam", required=True)

    a = ap.parse_args(argv)
    if a.cmd == "prepare":
        centers = exam.read_centers(a.centers)
        pw = _passphrase(a.passphrase_env, confirm=True) if (a.seal or a.passphrase_env) else None
        ex = exam.prepare(a.sources, centers, a.out, a.dpi, a.shift, passphrase=pw)
        print(f"{len(ex['pages'])} pages, {len(centers)} centers -> {a.out}  "
              f"(key {ex['pattern']['key_id']}, {'sealed' if pw else 'NOT sealed'})")
    elif a.cmd == "embed":
        exam.embed(a.exam, a.out, a.center, a.workers, _passphrase(a.passphrase_env, a.exam))
    elif a.cmd == "verify":
        state, problems = security.check_manifest(a.exam)
        print(f"manifest: {state}")
        for line in problems:
            print(f"  {line}")
        return 0 if state in ("ok", "unsigned") else 1
    else:
        state, problems = security.check_manifest(a.exam)
        if state == "failed":
            print("exam directory was modified, refusing to trace:", *problems, sep="\n  ")
            return 2
        r = trace.trace(a.exam, a.photos, log=lambda m: print(m, file=sys.stderr),
                        passphrase=_passphrase(a.passphrase_env, a.exam))
        if a.json:
            print(json.dumps(r, indent=2))
        else:
            print_report(r)
        return 0 if r["status"] == "MATCH" else 1


def print_report(r):
    print(f"\nVERDICT: {r['status']}   ({r['slots_read']} word slots read)")
    for m in r["matched"]:
        print(f"  -> {m['code']} {m['name']}  z={m['z']}  "
              f"chance an innocent center scores this high: 1e{m['log10_false_alarm']:.0f}")
    if r["status"] == "MULTIPLE_MATCHES":
        print("  Several centers match: the photos likely combine pages from more than one copy.")
    if r["tamper"]["suspected"]:
        print("  WARNING: page appears deliberately altered: " + "; ".join(r["tamper"]["reasons"]))
    print(f"  margin over next center: {r['margin_z']} z")
    print("  top candidates:")
    for c in r["ranking"]:
        print(f"    {c['code']:<12} z={c['z']:>7}  log10 false alarm={c['log10_false_alarm']}")


if __name__ == "__main__":
    sys.exit(main())
