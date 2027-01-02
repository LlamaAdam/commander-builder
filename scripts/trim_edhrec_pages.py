"""Trim capture-lane EDHREC pages into one offline bundle for build assist.

WHY (FP-021, 2026-12-20): `commander recs` and its G1 gate must be tested
and measured on REAL EDHREC documents, and the sandbox cannot reach EDHREC.
The CI capture lane (`url:` lines in tests/fixtures/_captures/request.txt)
saves each page verbatim as page_<sha8>.html plus a page_<sha8>.json
sidecar. 220 verbatim pages are 29 MB; this script keeps only the fields
the parsers read and writes one compressed JSON bundle that
`build_assist.load_bundle` (and `commander recs --pages`) can serve pages
from. It only DROPS keys: every kept value is byte-for-byte what EDHREC
served. Nothing here invents data.

    python scripts/trim_edhrec_pages.py <capture_dir> [<capture_dir> ...] -o bundle.json.xz
"""
from __future__ import annotations

import argparse
import gzip
import json
import lzma
import sys
from pathlib import Path

PREFIX = "https://json.edhrec.com/pages/"
#: Commander pages keep the statistics the advisor reads. Card pages keep
#: only the two counts `fit` is computed from (plus `url` on commander rows,
#: which is how the parser tells them from card rows): their unrounded `lift` floats
#: are most of the compressed size (4.3 MB gzip with them, 1.8 MB without) and nothing
#: reads them yet.
CARDVIEW_KEYS = ("name", "sanitized", "url", "num_decks", "potential_decks",
                 "synergy", "lift", "trend_zscore")
CARD_PAGE_CARDVIEW_KEYS = ("name", "url", "num_decks", "potential_decks", "lift")
CARD_KEYS = ("name", "sanitized", "type_line", "num_decks", "potential_decks")


def trim(payload: dict, keys=CARDVIEW_KEYS) -> dict:
    json_dict = payload["container"]["json_dict"]
    card = json_dict.get("card") or {}
    return {"container": {"json_dict": {
        "card": {k: card[k] for k in CARD_KEYS if k in card},
        "cardlists": [
            {"header": cl.get("header"), "tag": cl.get("tag"),
             "cardviews": [{k: cv[k] for k in keys if k in cv
                            and (k != "url" or keys is CARDVIEW_KEYS
                                 or str(cv[k]).startswith("/commanders/"))}
                           for cv in cl.get("cardviews") or []]}
            for cl in json_dict.get("cardlists") or []],
    }}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("capture_dirs", nargs="+", type=Path)
    ap.add_argument("-o", "--out", type=Path, required=True)
    ap.add_argument("--note", default="", help="free text recorded in _provenance")
    args = ap.parse_args(argv)
    pages: dict[str, dict] = {}
    sources: dict[str, dict] = {}
    for directory in args.capture_dirs:
        for sidecar in sorted(directory.glob("page_*.json")):
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            url = meta.get("url", "")
            if not url.startswith(PREFIX) or meta.get("status") != 200:
                continue
            body = sidecar.with_suffix(".html").read_bytes()
            key = url[len(PREFIX):-len(".json")]          # "cards/<slug>"
            pages[key] = trim(json.loads(body), CARD_PAGE_CARDVIEW_KEYS
                              if key.startswith("cards/") else CARDVIEW_KEYS)
            sources[key] = {"bytes": meta.get("bytes"), "capture": directory.name}
    if not pages:
        # Never write an empty bundle over an existing fixture: no page
        # with HTTP 200 under the prefix means the capture failed.
        print(f"no captured pages (HTTP 200, {PREFIX}...) in "
              f"{', '.join(str(d) for d in args.capture_dirs)}; "
              f"{args.out} not written", file=sys.stderr)
        return 1
    bundle = {
        "_provenance": {
            "source": PREFIX + "<key>.json, captured verbatim through the CI capture "
                      "lane's url: form (UA commander-builder/0.2, HTTP 200 each)",
            "trimmed": "container.json_dict only; every cardlist and every cardview kept; "
                       "cardview keys limited to " + "/".join(CARDVIEW_KEYS)
                       + " on commander pages and " + "/".join(CARD_PAGE_CARDVIEW_KEYS)
                       + " on card pages (lift dropped for size; url kept only where it is /commanders/...)"
                       + "; card limited to " + "/".join(CARD_KEYS)
                       + " (ids, images, prices, panels dropped). Values unrounded as served.",
            "note": args.note,
            "pages": len(pages),
            "raw_bytes": sum(s["bytes"] or 0 for s in sources.values()),
        },
        "pages": {k: pages[k] for k in sorted(pages)},
    }
    raw = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if args.out.suffix == ".xz":          # ~half the size of gzip on this data
        args.out.write_bytes(lzma.compress(raw, preset=9))
    elif args.out.suffix == ".gz":
        with open(args.out, "wb") as fh, gzip.GzipFile(fileobj=fh, mode="wb", mtime=0) as gz:
            gz.write(raw)
    else:
        args.out.write_bytes(raw)
    print(f"{len(pages)} pages, {len(raw)/1e6:.1f} MB trimmed, "
          f"{args.out.stat().st_size/1e6:.2f} MB on disk -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
