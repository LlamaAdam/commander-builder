"""User card-collection registry (ManaFoundry parity — owned-card
filtering).

ManaFoundry lets a user register the cards they actually own and then
filters/annotates deck suggestions by ownership. This module is the
storage + matching core for that feature; the advisor/proposer filter
stages and the web/CLI surfaces consume it.

Storage location — ``~/.commander-builder/collection.txt`` by default,
overridable via the ``COMMANDER_BUILDER_COLLECTION`` env var:

* The dot-dir-in-home convention deliberately matches ``_secrets.py``
  (``~/.commander-builder/credentials``): the collection is per-user
  machine-local data that must NEVER live inside the repo (it would be
  meaningless to other clones and noisy in git). It is NOT a secret,
  so none of the chmod/redaction machinery from config_store applies.
* The env override exists for tests/CI (point it at ``tmp_path``) and
  non-standard setups, mirroring ``COMMANDER_BUILDER_CREDENTIALS`` /
  ``COMMANDER_BUILDER_CONFIG``.
* The path is resolved at CALL time by ``collection_path()`` — never
  baked into a def-time default or module-level constant consumed by
  callers. This is the DEFAULT_DB_PATH lesson (see tests/conftest.py's
  ``_isolate_knowledge_log_default_path`` docstring): an import-time
  copy silently defeats every test monkeypatch and lets tests read the
  developer's real user dir.

File format — one card name per line, ``#`` comments and blank lines
ignored, an optional ``<qty> `` prefix tolerated and discarded:

    # commander-builder collection
    Sol Ring
    3 Lightning Bolt
    Malakir Rebirth

Quantities are deliberately NOT stored: Commander is a singleton
format, so ownership is a yes/no question per name — "do I own at
least one copy". Tolerating the qty prefix means a Moxfield bulk list
or a ``csv_to_lines`` conversion can be saved verbatim.

Name matching — ``name_key()`` folds to the lowercase FRONT FACE
(``split("//")[0].strip().lower()``). This is the exact convention the
web layer's ``deck_text_ops._dck_name_key`` and the core
``_card_list_refresh`` / ``edhrec_client`` DFC handling already use:
collection exports usually carry the full ``Malakir Rebirth //
Malakir Mire`` form while advisor recs / .dck lines usually carry only
the front face, and folding both sides bridges the drift. The helper
is REDEFINED here rather than imported from ``deck_text_ops`` because
core modules must never import from ``commander_builder.web`` (web
imports core, never the reverse — same layering note as
``import_formats``).

Basic lands are ALWAYS considered owned (see ``owns()``): every player
effectively has unlimited basics, and excluding "add 2 Islands" from a
manabase suggestion because the user never typed "Island" into their
collection would be pure noise.
"""
from __future__ import annotations

import os
import sys
import unicodedata
from pathlib import Path
from typing import Iterable, Optional

# Env override + default location. Same shape as _secrets.py's
# credentials resolution: override wins outright, otherwise the
# dot-dir in the user's home.
_OVERRIDE_ENV_VAR = "COMMANDER_BUILDER_COLLECTION"
_DEFAULT_DIR = ".commander-builder"
_DEFAULT_FILE = "collection.txt"

# Basic lands (plus Wastes) — mirrors web/deck_text_ops._BASIC_LANDS.
# Kept as a local frozenset for the same layering reason name_key is
# redefined here: core cannot import from web. Snow-Covered variants
# share the basic supertype and are handled by prefix-strip in
# ``_is_basic_land_key`` rather than enumerating six more names.
_BASIC_LAND_KEYS = frozenset(
    n.lower() for n in
    ("Forest", "Island", "Plains", "Swamp", "Mountain", "Wastes")
)
_SNOW_PREFIX = "snow-covered "


def name_key(name: str) -> str:
    """Matching key for a card name: case-folded front face.

    Same one-line convention as ``deck_text_ops._dck_name_key`` (see
    module docstring for why it's redefined rather than imported).
    Front-face names are unique across Magic cards, so the fold cannot
    collide two distinct cards.
    """
    return name.split("//", 1)[0].strip().lower()


# Typographic apostrophes / quotes a site or a hand edit may carry where
# Scryfall and Forge write ASCII ``'`` (R3 F-10: ``Protect=Jeska’s Will``
# protected nothing against the list's ``Jeska's Will``).
_APOSTROPHE_VARIANTS = str.maketrans({
    "\u2019": "'", "\u2018": "'", "\u02bc": "'", "\u2032": "'", "`": "'",
})


# Letters NFKD cannot decompose into base + combining mark, mapped to the
# ASCII spelling Scryfall and Forge use (R4-FU B-14, 2026-10-02): the
# ligatures and the Nordic/German letters that occur in printed card names.
_ASCII_LETTER_FOLDS = str.maketrans({
    "\u00e6": "ae", "\u00c6": "AE",   # æ Æ  ("Æther Vial" vs "Aether Vial")
    "\u0153": "oe", "\u0152": "OE",   # œ Œ
    "\u00f8": "o", "\u00d8": "O",     # ø Ø
    "\u00df": "ss",                    # ß
    "\u00f0": "d", "\u00d0": "D",     # ð Ð
    "\u00fe": "th", "\u00de": "TH",   # þ Þ
    "\u0142": "l", "\u0141": "L",     # ł Ł
})


def fold_diacritics(name: str) -> str:
    """``name`` with accents stripped and non-decomposable letters spelled
    in ASCII (R4-FU B-14, 2026-10-02): ``Lim-Dûl's`` -> ``Lim-Dul's``,
    ``Æther`` -> ``AEther``, ``Jötun`` -> ``Jotun``. NFKD splits each
    accented letter into base + combining mark and the marks (Unicode
    category ``Mn``) are dropped; the ligature table above covers the
    letters NFKD leaves whole. Case is NOT touched here — callers fold it
    themselves — and anything else non-ASCII is kept rather than dropped,
    so two different non-Latin names cannot collapse into one key."""
    decomposed = unicodedata.normalize("NFKD", name or "")
    stripped = "".join(
        ch for ch in decomposed if unicodedata.category(ch) != "Mn"
    )
    return stripped.translate(_ASCII_LETTER_FOLDS)


def match_key(name: str) -> str:
    """The SHARED matching key for card names across the primer / adopt
    lane (2026-09-03, R3 F-02): :func:`name_key` (case-folded front face)
    plus apostrophe folding, diacritic folding and whitespace collapse.

    WHY DIACRITICS FOLD HERE (R4-FU B-14, 2026-10-02). Scryfall spells
    ``Lim-Dûl's Vault`` and ``Aether Vial`` (it de-ligatured ``Æther`` in
    2016); Forge's card files, EDHREC slugs, older Moxfield exports and a
    hand-typed ``Protect=`` line carry the other spelling of each. Round
    4 executed both pairs through this key and found them unequal, so a
    ``Protect=Lim-Dul's Vault`` protected nothing against a deck that
    spells the û. Folding lives in THIS key and not in :func:`name_key`
    because ``name_key`` feeds the collection and the lift matrix, whose
    stored keys were written unfolded — changing it would orphan every
    existing key, whereas ``match_key`` is only ever compared against
    another ``match_key`` of the same run. A matching-semantics change,
    so it shipped separately from the R4 fix-now batch.

    WHY A SECOND KEY. Archidekt's card-link embeds carry a double-faced
    card as ``"Front // Back"`` while the ``.dck`` written by
    ``archidekt_client._entry_name`` carries the front face alone — two
    spellings of one card, compared casefold-only on both sides, so every
    DFC the author linked reported as "NOT in the list" and was never
    auto-protected. ``name_key`` already exists for exactly the front-face
    fold; this adds the two prose-side normalizations the primer lane
    needs (curly apostrophes, doubled spaces) without changing what
    ``name_key``'s existing callers see.
    """
    folded = name_key(
        fold_diacritics((name or "").translate(_APOSTROPHE_VARIANTS))
    )
    return " ".join(folded.split())


def _is_basic_land_key(key: str) -> bool:
    """True when a name-key is a basic land (Snow-Covered included)."""
    if key.startswith(_SNOW_PREFIX):
        key = key[len(_SNOW_PREFIX):]
    return key in _BASIC_LAND_KEYS


def collection_path() -> Path:
    """Resolve the active collection file path AT CALL TIME.

    Honors ``COMMANDER_BUILDER_COLLECTION`` first (tests / CI /
    non-standard setups), else ``~/.commander-builder/collection.txt``.
    The file may not exist — callers (``load_collection``) treat a
    missing file as "no collection registered", which keeps every
    ownership filter inert.
    """
    override = os.environ.get(_OVERRIDE_ENV_VAR)
    if override:
        return Path(override)
    return Path.home() / _DEFAULT_DIR / _DEFAULT_FILE


def parse_collection_lines(text: str) -> list[str]:
    """Parse plain collection text into an ordered, deduped name list.

    Accepts one name per line; ``#`` comments and blank lines are
    skipped; an optional ``<qty> `` prefix is stripped (ownership is
    boolean — see module docstring). Dedup is by ``name_key`` but the
    FIRST-SEEN original casing is preserved so ``save_collection``
    round-trips human-readable names, not lowercase keys.
    """
    out: list[str] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        # Strip a UTF-8 BOM (Excel/Notepad artifacts) so it can't glue
        # itself to the first name — same guard as import_formats.
        s = raw.strip().lstrip("﻿").strip()
        if not s or s.startswith("#"):
            continue
        # Optional quantity prefix ("3 Lightning Bolt"). Only strip a
        # LEADING all-digit token followed by whitespace — a card name
        # can never start with a bare number-then-space in Magic, so
        # this cannot eat a real name.
        parts = s.split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            s = parts[1].strip()
        if not s:
            continue
        key = name_key(s)
        if key and key not in seen:
            seen.add(key)
            out.append(s)
    return out


def parse_collection_text(text: str) -> list[str]:
    """Parse a pasted/uploaded collection blob — CSV or plain lines.

    CSV detection + conversion REUSE ``import_formats`` (the paste-
    import parsers landed one commit before this feature): a second
    hand-rolled CSV parser would inevitably drift on quoting/BOM/
    delimiter handling. ``csv_to_lines`` returns the plain
    ``<qty> <Name>`` shape, which ``parse_collection_lines`` already
    tolerates — so both input formats converge on one parser.

    Raises ``import_formats.ImportFormatError`` on a positively-
    detected CSV with a broken row (the web route maps it to a 400,
    mirroring the deck-paste route's contract). Plain text never
    errors — unparseable lines are just names we'll never match.
    """
    from .import_formats import _looks_like_csv, csv_to_lines
    if _looks_like_csv(text):
        text = csv_to_lines(text)
    return parse_collection_lines(text)


#: Files already warned about (one line per file per process).
_DECODE_WARNED: set[str] = set()


def load_collection(path: Optional[Path] = None) -> Optional[frozenset[str]]:
    """Load the registered collection as a frozenset of name-keys.

    Returns ``None`` when no collection file exists (or it can't be
    read) — the sentinel every filter stage reads as "feature not in
    use, stay inert". This is distinct from an EMPTY frozenset (a
    present-but-empty file), which means "user registered a collection
    containing nothing" and legitimately marks every non-basic add as
    unowned. A read error degrades to None rather than raising because
    a corrupt collection file must never break an audit — same
    degrade-to-defaults posture as ``config_store.load_config``.
    """
    target = path or collection_path()
    if not target.exists():
        return None
    try:
        raw = target.read_bytes()
    except OSError:
        return None
    # A file that is not valid UTF-8 (a cp1252 save with one curly
    # apostrophe) used to raise UnicodeDecodeError, a ValueError the
    # ``except OSError`` above never caught, and every audit crashed
    # (2027-01-01). Decode it anyway and say so, as
    # ``dck_utils.read_deck_text`` does. NOT ``return None``: None means
    # "no collection", which would silently turn owned-only mode into
    # unfiltered advice.
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        text = raw.decode("cp1252", errors="replace")
        key = str(target)
        if key not in _DECODE_WARNED:
            _DECODE_WARNED.add(key)
            print(
                f"[collection] WARN: {target.name} is not valid UTF-8 "
                f"(byte {exc.start}: {exc.reason}); read as Windows-1252 "
                f"instead. Re-save the file as UTF-8 - names with accents "
                f"may not match until you do.",
                file=sys.stderr, flush=True,
            )
    return frozenset(name_key(n) for n in parse_collection_lines(text))


def save_collection(names: Iterable[str], path: Optional[Path] = None) -> Path:
    """Persist a collection (original-casing names, one per line).

    Creates the parent directory if needed. Callers pass the output of
    ``parse_collection_text`` so the file stays deduped and readable.
    No chmod: the collection is not a secret (contrast _secrets.py).
    """
    target = path or collection_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    body = (
        "# commander-builder collection - one card name per line.\n"
        "# Managed via the web Settings panel or by editing directly.\n"
        + "\n".join(names)
    )
    target.write_text(body + "\n", encoding="utf-8")
    return target


def clear_collection(path: Optional[Path] = None) -> None:
    """Delete the collection file (unregister the collection).

    Deleting — rather than writing an empty file — restores the
    ``load_collection() is None`` inert state; an empty FILE would
    instead mean "I own nothing" and flag every suggestion (see
    ``load_collection``'s None-vs-empty contract). Missing file is a
    no-op.
    """
    target = path or collection_path()
    try:
        target.unlink()
    except FileNotFoundError:
        pass


def owns(collection_keys: frozenset[str], card_name: str) -> bool:
    """True when ``card_name`` counts as owned against a loaded
    collection: either its name-key is registered, or it is a basic
    land (always owned — see module docstring)."""
    key = name_key(card_name)
    return key in collection_keys or _is_basic_land_key(key)
