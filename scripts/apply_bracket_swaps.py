"""Apply card swaps to .dck files, then re-check each deck against its bracket.

WHY (2026-12-22): after WotC's bracket update of 2026-12-14 the owner's
``commander-bracket-audit`` listed several of his own decks above the
bracket in their ``[B<n>]`` tag. He chose to swap a few cards so each deck
fits its tag again, then carry on from there. This applies a list of
swaps (``deck,card_out,card_in`` CSV, extra columns ignored) and, before
anything is written, runs the same audit on the result, so the report
says per deck whether it now fits its bracket and, if not, why not.

Safety, in order:

* Dry run by default: nothing is written without ``--apply``.
* A swap is refused, and its deck left untouched, if the card going out
  is not in the deck's [Commander]/[Main] section, or the card coming in
  is already there (singleton).
* A swap is refused if the card coming in is banned in Commander, is
  outside the commander's colour identity, or cannot be resolved from the
  local card cache (``--allow-unresolved`` turns the last one into a
  "not checked" line, for a machine with no cache).
* A swap is refused if a basic land comes in for a card that is not a
  land: that fills the deck with basics. A land for a basic is a swap
  like any other.
* The swap list itself is checked first: a missing ``deck``, ``card_out``
  or ``card_in`` column, or a row with one of them blank, stops the run.
* The owner's own swap rules (``data/user_rules.yaml`` guards and the
  swap process steps 4 to 6: role floors, fixing rocks, multi-role cards,
  engine pieces, legend-rule copies) run on every swap. A swap that
  breaks one is printed as ``OWNER RULE`` with the reason and its deck is
  left untouched, unless ``--override-owner-rules`` is given (the rules
  are his, and a bracket fix can be a judgment call against them). Each
  rule the flag overrode is printed as ``OVERRIDDEN``. A deck with no
  ``[B<n>]`` tag is judged as bracket 5 (2026-12-31: it used to skip
  every owner rule).
* Two rules no flag lifts: Sol Ring, Arcane Signet and Command Tower
  are never cut, and a deck's
  ``Protect=`` cards are never cut. They hold for an untagged deck and
  under ``--override-owner-rules`` too.
* A deck file that is not valid UTF-8 is refused and left untouched: the
  undecodable bytes would be written back as U+FFFD and Forge would drop
  the card.
* ``--apply`` writes only decks whose every swap applied and whose card
  count is unchanged. A card on a line with a quantity above one
  (``36 Forest``) loses ONE copy; the line and its ``|SET|CN`` suffix
  stay. All other lines are kept as written, with the file's own line
  ends (LF stays LF, CRLF stays CRLF), and the write is atomic.
* The original is kept as ``<deck>.dck.bak``. A backup is never
  overwritten: when ``.bak`` already exists the copy is written as
  ``<deck>.dck.bak.<UTC time>``, so the first original survives every
  later ``--apply``.

    python scripts/apply_bracket_swaps.py scripts/bracket_downswaps_2026-12-22.csv
    python scripts/apply_bracket_swaps.py scripts/bracket_downswaps_2026-12-27.csv
    python scripts/apply_bracket_swaps.py <swaps.csv> --apply
    python scripts/apply_bracket_swaps.py <swaps.csv> --deck-dir D [--apply]
"""
from __future__ import annotations

import argparse
import csv
import re
import shutil
import sys
import tempfile
from collections import OrderedDict
from pathlib import Path

from commander_builder.atomic_io import atomic_write_text
from commander_builder.dck_utils import backup_path, parse_card_line, read_deck_text
from commander_builder.forge_names import forge_names_text

CARD_SECTIONS = ("[commander]", "[main]")

#: Basic lands are exempt from the singleton rule: bringing one in adds
#: to its existing line instead of being refused (2026-12-22: the owner's
#: dry run refused "Swamp is already in the deck").
BASICS = {"plains", "island", "swamp", "mountain", "forest", "wastes"} | {
    f"snow-covered {b}" for b in ("plains", "island", "swamp", "mountain", "forest", "wastes")}


def _key(name: str) -> str:
    """``collection.match_key``: case, apostrophes, diacritics and a
    ``// Back`` face do not make two cards of one (review F09)."""
    from commander_builder.collection import match_key
    return match_key(name)


_QTY_LINE = re.compile(r"^(\s*)(\d+)(\s+.*)$")


def _with_qty(raw: str, qty: int) -> str:
    """``raw`` with its leading quantity replaced; the name and any
    ``|SET|CN`` suffix are kept as written."""
    m = _QTY_LINE.match(raw)
    return f"{m.group(1)}{qty}{m.group(3)}"


def card_total(text: str) -> int:
    """Cards in [Commander] and [Main], counting quantities."""
    total = 0
    in_cards = False
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("[") and s.endswith("]"):
            in_cards = s.lower() in CARD_SECTIONS
            continue
        if in_cards:
            parsed = parse_card_line(s)
            if parsed and parsed[1]:
                total += parsed[0]
    return total


def apply_to_text(text: str, swaps: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """Return ``(new_text, problems)``; ``problems`` empty means every swap applied.

    One copy goes out and one copy comes in per swap. A cut on a line
    with a quantity above one lowers that quantity by one (2026-12-28:
    it used to remove the whole line, so cutting one Forest from
    ``36 Forest`` removed all 36). The card coming in gets its own
    ``1 <name>`` line, in the cut card's place when that line is gone,
    else right after it; a basic land that is already in the deck has
    its existing line raised by one instead.
    """
    # Each original line is a slot holding the lines written for it:
    # one, none (removed) or two (a new line added after it).
    slots: list[list] = [[raw] for raw in text.splitlines()]
    problems: list[str] = []
    card_slot: list[bool] = []
    in_cards = False
    for (raw,) in slots:
        s = raw.strip()
        if s.startswith("[") and s.endswith("]"):
            in_cards = s.lower() in CARD_SECTIONS
            card_slot.append(False)
        else:
            card_slot.append(in_cards)

    def locate(name: str):
        """``(slot, position, quantity)`` of the first line holding
        ``name`` as the deck now stands, or None. Looked up afresh for
        every swap, so a card written on two lines (two printings) can
        be cut twice."""
        for i, slot in enumerate(slots):
            if not card_slot[i]:
                continue
            for j, line in enumerate(slot):
                if line is None or not _QTY_LINE.match(line):
                    continue
                parsed = parse_card_line(line.strip())
                if parsed and parsed[1] and _key(parsed[1]) == _key(name):
                    return i, j, parsed[0]
        return None

    for out, add in swaps:
        basic = _key(add) in BASICS
        if locate(add) is not None and not basic:
            problems.append(f"{add} is already in the deck")
            continue
        where = locate(out)
        if where is None:
            problems.append(f"{out} is not in the deck")
            continue
        if _key(out) == _key(add):
            continue
        i, j, qty_out = where
        existing = locate(add) if basic else None
        if existing is not None:
            ai, aj, qty_add = existing
            slots[ai][aj] = _with_qty(slots[ai][aj], qty_add + 1)
        if qty_out > 1:
            slots[i][j] = _with_qty(slots[i][j], qty_out - 1)
            if existing is None:
                slots[i].insert(j + 1, f"1 {add}")
        elif existing is None:
            slots[i][j] = f"1 {add}"
        else:
            slots[i][j] = None
    trailing = "\n" if text.endswith("\n") else ""
    new_text = "\n".join(l for slot in slots for l in slot if l is not None) + trailing
    before, after = card_total(text), card_total(new_text)
    if not problems and before != after:
        problems.append(f"the card count would change from {before} to {after}")
    return new_text, problems


def incoming_findings(text: str, swaps: list[tuple[str, str]], *,
                      card_lookup=None,
                      allow_unresolved: bool = False) -> tuple[list[str], list[str]]:
    """``(refusals, not_checked)`` for the cards coming in: banned in
    Commander, outside the commander's colour identity, or not
    resolvable. ``card_lookup(name)`` returns a card object or None;
    default: the local card cache only (nothing is fetched)."""
    from commander_builder import ban_list
    from commander_builder.dck_utils import section_card_names

    if card_lookup is None:
        def card_lookup(name):
            from commander_builder.scryfall_client import lookup_card
            return lookup_card(name, cache_only=True)

    def resolve(name):
        try:
            return card_lookup(name)
        except Exception:  # noqa: BLE001 - a broken cache entry is "not resolved"
            return None

    refusals: list[str] = []
    notes: list[str] = []
    identity: set[str] | None = set()
    for commander in section_card_names(text, "Commander"):
        ci = (resolve(commander) or {}).get("color_identity")
        if not isinstance(ci, list):
            identity = None
            notes.append(f"colour identity: commander {commander} could not be "
                         f"resolved, so the incoming cards' colours were not checked")
            break
        identity |= set(ci)
    # A basic land coming in for a card that is not a land fills the
    # deck with basics (2026-12-28: five padded v2 files). Land for
    # basic stays allowed: "Gemstone Caverns out, Swamp in".
    for out, add in swaps:
        if _key(add) not in BASICS or _key(out) in BASICS:
            continue
        type_line = (resolve(out) or {}).get("type_line")
        if not type_line:
            notes.append(f"{out} could not be resolved from the local card cache, "
                         f"so it was not checked that {add} replaces a land")
        elif "land" not in str(type_line).split("//")[0].lower():
            refusals.append(f"{add} is a basic land and {out} is not a land: the "
                            f"swap would fill the deck with basics")
    seen: set[str] = set()
    for _out, add in swaps:
        if _key(add) in seen:
            continue
        seen.add(_key(add))
        card = resolve(add)
        if card is None:
            line = (f"{add} could not be resolved from the local card cache "
                    f"(ban list and colour identity unknown)")
            if allow_unresolved:
                notes.append(line)
            else:
                refusals.append(f"{line}; --allow-unresolved to apply anyway")
        from commander_builder.swap_legality import plain_name
        found = ban_list.check_banned([plain_name(add)],
                                      lookup=lambda n, c=card: (c, None))
        for kind, why in (("banned", "is banned in Commander"),
                          ("not_in_format", "is not legal in Commander")):
            for hit in found[kind]:
                refusals.append(f"{add} {why} ({hit['source']})")
        if card is None or identity is None:
            continue
        ci = card.get("color_identity")
        if not isinstance(ci, list):
            notes.append(f"colour identity of {add} unknown; not checked")
        elif not set(ci) <= identity:
            outside = "".join(sorted(set(ci) - identity))
            refusals.append(f"{add} is outside the commander's colour identity "
                            f"({''.join(sorted(identity)) or 'colourless'}): it adds {outside}")
    return refusals, notes


class _AlreadyChecked:
    """Stands in for ``swap_legality.LegalityChecker`` in
    ``owner_rule_findings``: the ban list, the colour identity and "is it
    a card" were answered by ``incoming_findings`` (with this script's
    ``card_lookup`` and ``--allow-unresolved``), so they are not asked a
    second time under the name of an owner rule."""

    def check(self, _add):
        from commander_builder.swap_legality import Finding
        return Finding()


def never_cut_findings(text: str, swaps: list[tuple[str, str]]) -> list[str]:
    """Cuts no flag and no missing bracket tag allows: Sol Ring, Arcane
    Signet and Command Tower (``staples.PROTECTED_STAPLES``), and the
    deck's own ``Protect=`` cards (2026-12-31, review F11: both were
    skipped for a file with no ``[B<n>]`` tag, and lifted by
    ``--override-owner-rules``)."""
    from commander_builder import user_guards
    from commander_builder.web._helpers import read_protected_cards
    protected = {_key(p) for p in read_protected_cards(text)}
    out: list[str] = []
    for cut, _add in swaps:
        if user_guards.cuts_protected_staple(cut):
            from commander_builder.staples import protected_staple_reason
            out.append(f"sol_ring: {protected_staple_reason(cut)}")
        elif _key(cut) in protected:
            out.append(f"protected_cards: {cut} is on the deck's protect list")
    return out


def owner_rule_findings(text: str, swaps: list[tuple[str, str]], bracket: int,
                        *, card_lookup=None) -> tuple[list[str], list[str]]:
    """``(refusals, not_checked)`` from the owner's guards, one swap at a
    time on a running copy of the deck (so the second swap is judged
    against the deck as the first one left it)."""
    from commander_builder import user_guards
    from commander_builder.bracket_audit import offline_game_changers
    from commander_builder.web._helpers import read_protected_cards

    refusals: list[str] = []
    notes: list[str] = []
    running = text
    # The deck's own ``Protect=`` lines (2026-12-28: they were not passed
    # on, so a protected card could be cut by a swap list).
    protected = read_protected_cards(text)
    with offline_game_changers():
        for out, add in swaps:
            outcome = user_guards.filter_swaps(
                running, [add], [out], bracket=bracket, card_lookup=card_lookup,
                protected=protected, legality=_AlreadyChecked())
            for r in outcome.refusals:
                refusals.append(f"{r.guard}: {r.reason}")
            for n in outcome.not_checked:
                d = n.to_dict() if hasattr(n, "to_dict") else {"reason": str(n)}
                notes.append(f"{d.get('guard', 'check')}: {d.get('reason', d)}")
            running, _ = apply_to_text(running, [(out, add)])
    return refusals, notes


REQUIRED_COLUMNS = ("deck", "card_out", "card_in")


def _rows(path: Path) -> list[tuple[int, dict]]:
    """``(line number, row)`` for every data row of the swap list.

    Read as ``utf-8-sig`` so a list saved by Excel (which writes a byte
    order mark) still has a first column called ``deck``. Raises
    ValueError when a required column is missing or a row leaves one
    blank: before 2026-12-28 such rows were skipped without a word, so a
    typo in the header made the whole list "apply" nothing.
    """
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        header = [(h or "").strip() for h in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED_COLUMNS if c not in header]
        if missing:
            raise ValueError(
                f"{path.name}: missing column(s) {', '.join(missing)}; the header "
                f"must have deck, card_out, card_in (found: {', '.join(header) or 'nothing'})")
        rows: list[tuple[int, dict]] = []
        bad: list[str] = []
        for row in reader:
            clean = {(k or "").strip(): (v or "").strip() if isinstance(v, str) else ""
                     for k, v in row.items() if k is not None}
            blank = [c for c in REQUIRED_COLUMNS if not clean.get(c)]
            if blank:
                bad.append(f"line {reader.line_num}: blank {', '.join(blank)}")
            rows.append((reader.line_num, clean))
    if bad:
        raise ValueError(f"{path.name}: {len(bad)} row(s) cannot be read as a swap: "
                         + "; ".join(bad))
    return rows


def read_swaps(path: Path) -> "OrderedDict[str, list[tuple[str, str]]]":
    by_deck: "OrderedDict[str, list[tuple[str, str]]]" = OrderedDict()
    for _line, row in _rows(path):
        by_deck.setdefault(row["deck"], []).append((row["card_out"], row["card_in"]))
    return by_deck


def read_targets(path: Path) -> dict[str, int]:
    """Optional ``target_bracket`` column (2026-12-28): the bracket the
    owner wants a deck to END at when that differs from the ``[B<n>]`` in
    its file name (Dog Moves: tagged B4, wanted at B2). The swaps are then
    judged against the target, and ``--apply`` writes the deck under the
    retagged name, keeping the old file as ``<old name>.bak``."""
    targets: dict[str, int] = {}
    for _line, row in _rows(path):
        deck = row["deck"]
        raw = row.get("target_bracket") or ""
        if raw:
            value = int(raw)
            if not 1 <= value <= 5:
                raise ValueError(f"target_bracket must be 1 to 5, got {raw!r} for {deck}")
            if targets.setdefault(deck, value) != value:
                raise ValueError(f"two different target_bracket values for {deck}")
    return targets


def retagged_name(name: str, bracket: int) -> str:
    """``[USER] Dog Moves [B4].dck`` at 2 is ``[USER] Dog Moves [B2].dck``."""
    import re
    new, n = re.subn(r"\[B[1-5]\](?=\.dck$)", f"[B{bracket}]", name)
    if n != 1:
        raise ValueError(f"no [B<n>] tag before .dck in {name!r}")
    return new


def main(argv: list[str] | None = None, *, card_lookup=None) -> int:
    """``card_lookup(name)`` resolves a card for the incoming-card checks
    and the owner's rules; default: the local card cache."""
    from commander_builder.bracket_audit import audit_deck, offline_game_changers
    from commander_builder.pool_curator import DECK_DIR

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("swaps", help="CSV with deck, card_out, card_in columns")
    ap.add_argument("--deck-dir", default=None, help=f"directory of .dck files (default: {DECK_DIR})")
    ap.add_argument("--apply", action="store_true",
                    help="write the decks (the original is kept as .bak; an "
                         "existing .bak is never overwritten)")
    ap.add_argument("--allow-unresolved", action="store_true",
                    help="apply a swap whose incoming card is not in the local card "
                         "cache (its ban and colour checks are then not made)")
    ap.add_argument("--override-owner-rules", action="store_true",
                    help="apply swaps even when one breaks the owner's own swap "
                         "rules; each overridden rule is printed. Never lifts "
                         "'Sol Ring, Arcane Signet and Command Tower are never cut' or a deck's Protect= cards")
    args = ap.parse_args(argv)
    deck_dir = Path(args.deck_dir) if args.deck_dir else DECK_DIR
    if not deck_dir.is_dir():
        print(f"ERROR: deck directory not found: {deck_dir}", file=sys.stderr)
        return 2

    mode = "APPLY" if args.apply else "dry run (nothing written; --apply to write)"
    print(f"apply_bracket_swaps -- {mode}\n  deck dir: {deck_dir}")
    written = refused = still_over = with_banned = 0
    try:
        targets = read_targets(Path(args.swaps))
        swap_list = read_swaps(Path(args.swaps))
    except (OSError, ValueError) as exc:
        print(f"ERROR: swap list not usable, nothing done: {exc}", file=sys.stderr)
        return 2
    for deck, swaps in swap_list.items():
        path = deck_dir / deck
        print(f"\n{deck}")
        target = targets.get(deck)
        out_name = retagged_name(deck, target) if target else deck
        if out_name != deck:
            print(f"    target: Bracket {target}; written as {out_name}")
        for out, add in swaps:
            print(f"    OUT {out}  ->  IN {add}")
        if not path.is_file():
            print("    REFUSED: deck file not found")
            refused += 1
            continue
        try:
            path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            # Review F19: read_deck_text would put U+FFFD in place of the
            # bad byte and the script would write it back.
            print(f"    REFUSED: the deck file is not valid UTF-8 (byte "
                  f"{exc.start}); re-save it as UTF-8. Deck left unchanged")
            refused += 1
            continue
        text = read_deck_text(path, warn=False)
        new_text, problems = apply_to_text(text, swaps)
        # Names as Forge accepts them (2026-12-28): a swap list names a
        # double-faced card "Front // Back", and Forge drops that line.
        name_fix = forge_names_text(new_text, card_lookup)
        new_text = name_fix.text
        for old_line, new_line in name_fix.changes:
            print(f"    Forge name: {old_line}  ->  {new_line}")
        for name in name_fix.unresolved:
            print(f"    Forge name not checked (no card data): {name}")
        if problems:
            for p in problems:
                print(f"    REFUSED: {p}")
            print("    deck left unchanged")
            refused += 1
            continue
        bad, unchecked = incoming_findings(
            text, swaps, card_lookup=card_lookup,
            allow_unresolved=args.allow_unresolved)
        for line in bad:
            print(f"    REFUSED: {line}")
        for line in unchecked:
            print(f"    not checked: {line}")
        if bad:
            print("    deck left unchanged")
            refused += 1
            continue
        never = never_cut_findings(text, swaps)
        for line in never:
            print(f"    OWNER RULE: {line}")
        if never:
            print("    deck left unchanged (no flag lifts this rule)")
            refused += 1
            continue
        from commander_builder.bracket_audit import declared_bracket
        declared = declared_bracket(out_name)
        if declared is None:
            # As the deck writer does: an untagged file is bracket 5, where
            # no Game Changer is barred and every other rule still runs.
            print("    no [B<n>] tag: the owner's rules are judged as bracket 5")
        broken, notes = owner_rule_findings(
            text, swaps, declared if declared is not None else 5,
            card_lookup=card_lookup)
        for b in broken:
            print(f"    OWNER RULE: {b}")
        for n in notes:
            print(f"    owner rule not checked: {n}")
        if broken and not args.override_owner_rules:
            print("    deck left unchanged (--override-owner-rules to apply anyway)")
            refused += 1
            continue
        for b in broken:
            print(f"    OVERRIDDEN by --override-owner-rules: {b}")
        with tempfile.TemporaryDirectory() as tmp, offline_game_changers():
            probe = Path(tmp) / out_name
            probe.write_text(new_text, encoding="utf-8")
            finding = audit_deck(probe)
        banned_now = list(finding.get("banned") or [])
        if banned_now:
            # Said instead of "fits B<n>": a deck holding a banned card is
            # not a legal Commander deck in any bracket.
            with_banned += 1
            print(f"    after the swaps: holds banned card(s): {', '.join(banned_now)}; "
                  f"not a legal Commander deck in any bracket")
            incoming = {_key(add) for _out, add in swaps}
            if any(_key(b) in incoming for b in banned_now):
                print("    REFUSED: a card coming in is banned; deck left unchanged")
                refused += 1
                continue
        if finding["contradicted"]:
            still_over += 1
            print(f"    after the swaps: still above B{finding['declared']} "
                  f"(rules floor B{finding['floor']}):")
            for r in finding["reasons"]:
                print(f"      - {r}")
        elif finding.get("errors"):
            # The bracket check itself failed, so "fits" is not known.
            print(f"    after the swaps: bracket NOT CHECKED "
                  f"({'; '.join(finding['errors'])})")
        elif not banned_now:
            print(f"    after the swaps: fits B{finding['declared']} ({finding['estimate_note']})")
        # 2026-12-27: a combo that needs a third card sets no two-card
        # floor; it is still said, so the owner can raise it at the table.
        for flag in finding.get("rule_zero_flags") or []:
            print(f"    rule zero: {flag}")
        for u in finding["unchecked"]:
            print(f"    not checked: {u}")
        if args.apply:
            dest = path.with_name(out_name)
            if dest != path and dest.exists():
                print(f"    REFUSED: {out_name} already exists; deck left unchanged")
                refused += 1
                continue
            if card_total(new_text) != card_total(text):
                print("    REFUSED: the card count changed; deck left unchanged")
                refused += 1
                continue
            backup = backup_path(path)
            shutil.copy2(path, backup)
            print(f"    original kept as {backup.name}")
            # The file's own line ends, written atomically (a crash leaves
            # the original, which is also in the backup).
            eol = "\r\n" if "\r\n" in text else "\n"
            atomic_write_text(
                dest, new_text.replace("\r\n", "\n").replace("\n", eol))
            if dest != path:
                path.unlink()
        written += 1
    verb = "wrote" if args.apply else "would write"
    print(f"\n{verb} {written} deck(s){'' if args.apply else ' (dry run, nothing written)'}; "
          f"refused {refused}; still above their bracket after swaps: {still_over}"
          + (f"; holding a banned card: {with_banned}" if with_banned else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
