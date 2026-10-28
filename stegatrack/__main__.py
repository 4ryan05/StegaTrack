import argparse
import json
import os
import sys

from . import exam, trace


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
    p.add_argument("--seed", type=int)

    e = sub.add_parser("embed", help="write one marked PDF per center")
    e.add_argument("--exam", required=True)
    e.add_argument("--out", required=True, help="directory for <center>.pdf files")
    e.add_argument("--center", action="append", help="only these center codes (repeatable)")
    e.add_argument("--workers", type=int, default=os.cpu_count() or 1,
                   help="parallel processes (default: all CPU cores)")

    t = sub.add_parser("trace", help="find which center a leaked photo came from")
    t.add_argument("--exam", required=True)
    t.add_argument("photos", nargs="+", help="one or more photos of the same leaked copy")
    t.add_argument("--json", action="store_true", help="print the full result as JSON")

    a = ap.parse_args(argv)
    if a.cmd == "prepare":
        centers = exam.read_centers(a.centers)
        ex = exam.prepare(a.sources, centers, a.out, a.dpi, a.shift, a.seed)
        print(f"{len(ex['pages'])} pages, {len(centers)} centers -> {a.out}")
    elif a.cmd == "embed":
        exam.embed(a.exam, a.out, a.center, a.workers)
    else:
        r = trace.trace(a.exam, a.photos, log=lambda m: print(m, file=sys.stderr))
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
    print(f"  margin over next center: {r['margin_z']} z")
    print("  top candidates:")
    for c in r["ranking"]:
        print(f"    {c['code']:<12} z={c['z']:>7}  log10 false alarm={c['log10_false_alarm']}")


if __name__ == "__main__":
    sys.exit(main())
