"""Commander Spellbook's bracket estimate, as a second opinion.

WHY THIS MODULE (2026-12-26, owner-approved "Spellbook second opinion on
brackets"). The tool's own bracket floor comes from name lists and the
top-1,500 combo capture. Commander Spellbook runs its own estimate over
its whole combo database and classifies things the tool only partly
sees (lock, skip-turn and control-opponents combos, mass land denial,
extra turns). Asking it and showing where the two disagree gives the
owner a flag to look at. It never changes the tool's own verdict: the
owner's ``swap_process.yaml`` calls Spellbook's estimate
``unofficial_may_lag_rules``.

WHAT IS HERE. One POST per deck to ``/estimate-bracket`` (the request
half below is what the CI capture lane runs, so captured fixtures are
this code's own output), then a parser pinned against real captured
responses. The letter-to-bracket map is read from the owner's file
through ``swap_process``; there is no second copy here.

Core-layer module: no web imports. Nothing here raises on a network or
shape problem; the caller gets a "not checked" result with the reason.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from .combo_detection import USER_AGENT

ESTIMATE_URL = "https://backend.commanderspellbook.com/estimate-bracket"
REQUEST_TIMEOUT_SEC = 60
#: Pause between two requests (the audit sends one per deck).
REQUEST_SLEEP_SEC = 1.5

# (url, body bytes, headers) -> (status, response headers, body bytes).
# HTTP error statuses are RETURNED, not raised; only a transport failure
# (DNS, TLS, timeout) raises OSError.
Opener = Callable[[str, bytes, dict], tuple[int, dict, bytes]]


def split_deck(deck_text: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """``(commanders, main)`` as ``(quantity, name)`` pairs, in deck order."""
    from .dck_utils import iter_section_lines, parse_card_line

    def section(name: str) -> list[tuple[int, str]]:
        out = []
        for line in iter_section_lines(deck_text or "", name):
            parsed = parse_card_line(line)
            if parsed and parsed[1]:
                out.append(parsed)
        return out

    return section("Commander"), section("Main")


def deck_request(commanders: list[tuple[int, str]],
                 main: list[tuple[int, str]]) -> dict:
    """The ``DeckRequest`` body: two arrays of ``{card, quantity}``."""
    def rows(cards):
        return [{"card": name, "quantity": qty} for qty, name in cards]
    return {"commanders": rows(commanders), "main": rows(main)}


def deck_key(commanders: list[tuple[int, str]],
             main: list[tuple[int, str]]) -> str:
    """Stable id of a deck's card set (order and casing do not matter)."""
    def norm(cards):
        return sorted(f"{qty} {name.lower()}" for qty, name in cards)
    blob = json.dumps({"c": norm(commanders), "m": norm(main)},
                      separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _urllib_opener(url: str, body: bytes, headers: dict) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        # A refusal (401, 404, 429 ...) is an answer: hand it back.
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, exc.read()


def post_estimate(body: dict, *, url: str = ESTIMATE_URL,
                  opener: Optional[Opener] = None) -> dict:
    """POST one deck. Returns ``{url, status, headers, body, error,
    elapsed_sec}``; ``status`` is None and ``error`` set when the request
    never got an HTTP answer. Never raises."""
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json",
               "Content-Type": "application/json"}
    t0 = time.monotonic()
    out = {"url": url, "status": None, "headers": {}, "body": b"", "error": None}
    try:
        status, resp_headers, raw = (opener or _urllib_opener)(url, payload, headers)
        out.update(status=status, headers=resp_headers, body=raw)
    except Exception as exc:  # noqa: BLE001 - a second opinion must not raise
        out["error"] = f"{type(exc).__name__}: {exc}"
    out["elapsed_sec"] = round(time.monotonic() - t0, 2)
    return out


# --------------------------------------------------------------------------- #
# CI capture lane (`estimate-bracket:` form of
# .github/workflows/fetch-archidekt-capture.yml). The sandbox cannot reach
# commanderspellbook.com, so the lane runs THIS request code in a GitHub
# runner and saves what came back, byte for byte.
# --------------------------------------------------------------------------- #
def _deck_from_ref(ref: str) -> tuple[str, list[tuple[int, str]], list[tuple[int, str]]]:
    """``<path.dck>`` or ``<corpus.json>#<deck name substring>`` ->
    ``(label, commanders, main)``."""
    path, _, pick = ref.partition("#")
    p = Path(path.strip())
    if p.suffix.lower() == ".json":
        decks = json.loads(p.read_text(encoding="utf-8"))["decks"]
        decks = list(decks.values()) if isinstance(decks, dict) else decks
        hits = [d for d in decks if pick.strip().lower() in d["name"].lower()]
        if len(hits) != 1:
            raise SystemExit(f"{ref!r}: {len(hits)} corpus decks match, need exactly 1")
        deck = hits[0]
        return (deck["name"].strip(), [(1, c) for c in deck["commanders"]],
                [(1, c) for c in deck["cards"]])
    from .dck_utils import read_deck_text
    commanders, main = split_deck(read_deck_text(p, warn=False))
    return p.stem, commanders, main


def capture_requests(request_file: Path, out_dir: Path, *,
                     opener: Optional[Opener] = None,
                     sleep: Callable[[float], None] = time.sleep) -> int:
    """Run every ``estimate-bracket: <ref>`` line of ``request_file``.

    Per deck: ``spellbook_bracket_<key>.body`` (the response bytes,
    untouched) and ``spellbook_bracket_<key>.json`` (what was sent, the
    status, every response header). A refusal is captured like a success.
    If the bare URL answers 404/405/301/308 the trailing-slash form is
    tried once and both attempts are recorded.
    """
    refs = [line.split(":", 1)[1].strip()
            for line in request_file.read_text(encoding="utf-8").splitlines()
            if line.startswith("estimate-bracket:")]
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, ref in enumerate(refs):
        if i:
            sleep(REQUEST_SLEEP_SEC)
        label, commanders, main = _deck_from_ref(ref)
        body = deck_request(commanders, main)
        key = deck_key(commanders, main)
        attempts = [post_estimate(body, opener=opener)]
        if attempts[0]["status"] in (301, 308, 404, 405):
            sleep(REQUEST_SLEEP_SEC)
            attempts.append(post_estimate(body, url=ESTIMATE_URL + "/", opener=opener))
        final = attempts[-1]
        (out_dir / f"spellbook_bracket_{key}.body").write_bytes(final["body"])
        meta = {
            "ref": ref, "deck": label, "deck_key": key,
            "captured": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "request": {"method": "POST", "content_type": "application/json",
                        "user_agent": USER_AGENT, "auth": "none", "body": body},
            "attempts": [
                {"url": a["url"], "status": a["status"], "error": a["error"],
                 "elapsed_sec": a["elapsed_sec"], "bytes": len(a["body"]),
                 "headers": {k: v for k, v in a["headers"].items()
                             if k.lower() != "set-cookie"},
                 # A superseded attempt's body is small (an error page);
                 # keep its head so the refusal is on record.
                 **({"body_head": a["body"][:2000].decode("utf-8", "replace")}
                    if a is not final else {})}
                for a in attempts
            ],
        }
        (out_dir / f"spellbook_bracket_{key}.json").write_text(
            json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"{label}: status={final['status']} error={final['error']} "
              f"bytes={len(final['body'])} in {final['elapsed_sec']}s "
              f"({len(commanders)} commander(s), {len(main)} main) -> {key}")
        print("  head:", final["body"][:300].decode("utf-8", "replace"))
    return len(refs)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m commander_builder.spellbook_bracket",
        description="Capture Commander Spellbook /estimate-bracket replies "
                    "(CI capture lane).")
    ap.add_argument("--capture-request", type=Path, required=True,
                    help="request.txt holding `estimate-bracket: <ref>` lines")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    n = capture_requests(args.capture_request, args.out)
    print(f"estimate-bracket: {n} deck(s) captured")
    return 0


if __name__ == "__main__":
    sys.exit(main())
