"""Does a deck hold the extra piece a Commander Spellbook combo needs?

WHY THIS MODULE (2026-12-22, owner request). Commander Spellbook lists
many combos by their named cards plus a REQUIRED extra piece described by
a template, e.g. Hullbreaker Horror + Sol Ring needs "a permanent castable
for {C}" in hand, and Inexorable Tide + Evolution Witness needs two
"creatures with mana value 0 and toughness 0". Before this, the repo kept
only the named cards, so every such combo counted as a two-card combo in
every deck holding both cards, whether or not the deck could ever loop.
The owner's Hash deck was floored at Bracket 4 for a loop it cannot make.

WotC's rule is "No two-card combos that create a loop, lock, or win".
Community readings (the guide the owner relied on) treat a TRIVIAL
prerequisite (any life gain, any creature to equip) as still two cards,
but a specific missing piece as no combo at all. Spellbook encodes exactly
the specific pieces as templates, with a Scryfall query; this module
evaluates that query against the deck's own cards.

Three answers, kept apart on purpose:

``met``         the deck has enough cards (other than the combo's named
                cards) that match every template: the combo is real here.
``missing``     every template could be evaluated and the deck lacks at
                least one: the combo is not in this deck.
``unchecked``   a template's query uses a term this evaluator does not
                implement (Scryfall's ``otag:``, regexes), a card's text is
                not in the local oracle cache, a card's snapshot lacks the
                field a term reads (see :class:`Unknown`), or the template
                has no query.
                The caller must keep the combo (the conservative reading)
                and say it was not checked.

Supported query terms: ``t:``/``type:``, ``o:``/``oracle:`` (word or
quoted text, ``~`` read as the card's own name), ``kw:``/``keyword:``,
``c:``/``color:`` (colour letters), ``mv``/``cmc`` and ``pow``/``tou``
with ``= < <= > >=``, ``mana=`` (exact printed mana cost; a card with no
mana cost, such as a land, matches no ``mana=`` term),
``is:permanent``, ``!"Exact Name"``, ``-`` negation, ``or`` and
parentheses. Anything else raises :class:`Unsupported`.

Core-layer module: no web imports, no network.
"""
from __future__ import annotations

import re
from typing import Callable, Iterable, Optional

CardLookup = Callable[[str], Optional[dict]]

PERMANENT_TYPES = ("artifact", "creature", "enchantment", "land",
                   "planeswalker", "battle")


class Unsupported(ValueError):
    """The query uses a term this evaluator does not implement."""


class Unknown(LookupError):
    """A term needs a field this card's snapshot does not carry.

    Many local snapshots are slim: ``name``, ``type_line``, ``oracle_text``,
    ``mana_cost``, ``cmc``, ``colors`` and ``color_identity`` only. On such
    a card ``keyword:persist`` or ``tou=0`` has nothing to read. Answering
    False made a required piece the deck holds read as "missing", and the
    combo was dropped without a word. A predicate raises this instead and
    :func:`check_requirements` counts the card as not readable."""


def _all(parts: list, card: dict) -> bool:
    """AND over predicates: a False term settles it; otherwise a term that
    could not be read leaves the answer unknown."""
    unknown: Optional[Unknown] = None
    for p in parts:
        try:
            if not p(card):
                return False
        except Unknown as exc:
            unknown = unknown or exc
    if unknown is not None:
        raise unknown
    return True


def _any(parts: list, card: dict) -> bool:
    """OR over predicates: a True term settles it; otherwise a term that
    could not be read leaves the answer unknown."""
    unknown: Optional[Unknown] = None
    for p in parts:
        try:
            if p(card):
                return True
        except Unknown as exc:
            unknown = unknown or exc
    if unknown is not None:
        raise unknown
    return False


# --------------------------------------------------------------------------- #
# Card fields
# --------------------------------------------------------------------------- #

def _faces(card: dict) -> list[dict]:
    faces = card.get("card_faces")
    return faces if isinstance(faces, list) and faces else [card]


def _type_line(card: dict) -> str:
    return " // ".join(str(f.get("type_line") or card.get("type_line") or "")
                       for f in _faces(card)).lower()


def _oracle(card: dict) -> str:
    name = str(card.get("name") or "")
    text = "\n".join(str(f.get("oracle_text") or "") for f in _faces(card))
    return text.replace(name, "~").lower()


def _num(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _stat(card: dict, key: str) -> Optional[float]:
    vals = [_num(f.get(key)) for f in _faces(card)]
    vals = [v for v in vals if v is not None]
    return vals[0] if vals else None


def _has_field(card: dict, key: str) -> bool:
    """Does the snapshot carry ``key`` at all (top level or on a face)?
    A full snapshot of a card with no power still has the key, as None."""
    return key in card or any(key in f for f in _faces(card))


def _may_have_stats(card: dict) -> bool:
    """Could this card have a power and toughness? Unknown type reads yes."""
    line = _type_line(card)
    return not line.strip(" /") or any(
        t in line for t in ("creature", "vehicle", "spacecraft"))


def _front_name(name) -> str:
    """Front face, with accents and apostrophes folded
    (``collection.match_key``), so a deck's spelling of a combo's own
    card is recognised as that card."""
    from .collection import match_key
    return match_key(str(name))


def _mana_cost(card: dict) -> str:
    return str(_faces(card)[0].get("mana_cost") or card.get("mana_cost") or "")


# --------------------------------------------------------------------------- #
# Query parsing
# --------------------------------------------------------------------------- #

_TOKEN = re.compile(r'\s*(\(|\)|-?!?"[^"]*"|-?[^\s()]+:"[^"]*"|-?[^\s()]+/[^/]*/|-?[^\s()]+)')
_CMP = re.compile(r"^(mv|cmc|pow|power|tou|toughness)(<=|>=|=|<|>|:)(.+)$")


def _tokens(query: str) -> list[str]:
    out: list[str] = []
    pos = 0
    query = query.strip()
    while pos < len(query):
        m = _TOKEN.match(query, pos)
        if not m or m.end() == pos:
            raise Unsupported(f"cannot read query near {query[pos:pos + 20]!r}")
        out.append(m.group(1))
        pos = m.end()
    return out


def _term(tok: str) -> Callable[[dict], bool]:
    neg = tok.startswith("-")
    if neg:
        tok = tok[1:]
    pred = _positive_term(tok)
    return (lambda c: not pred(c)) if neg else pred


def _unquote(v: str) -> str:
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] == '"' else v


def _positive_term(tok: str) -> Callable[[dict], bool]:
    low = tok.lower()
    if low.startswith('!"'):
        name = _unquote(tok[1:]).lower()
        return lambda c: str(c.get("name") or "").lower() == name
    if low == "is:permanent":
        return lambda c: any(t in _type_line(c) for t in PERMANENT_TYPES)
    m = _CMP.match(low)
    if m:
        field, op, raw = m.groups()
        val = _num(raw)
        if val is None:
            raise Unsupported(tok)
        key = {"mv": "cmc", "cmc": "cmc", "pow": "power", "power": "power",
               "tou": "toughness", "toughness": "toughness"}[field]
        op = "=" if op == ":" else op

        def cmp(c: dict) -> bool:
            have = _num(c.get("cmc")) if key == "cmc" else _stat(c, key)
            if have is None:
                if not _has_field(c, key) and (key == "cmc" or _may_have_stats(c)):
                    raise Unknown(f"{c.get('name') or '?'}: no {key} in the snapshot")
                return False
            return {"=": have == val, "<": have < val, "<=": have <= val,
                    ">": have > val, ">=": have >= val}[op]
        return cmp
    if ":" not in low and "=" not in low:
        raise Unsupported(tok)
    if low.startswith("mana="):
        # Scryfall's ``mana=`` compares the PRINTED cost. A card with no
        # mana cost at all (every land, Lotus Bloom, Ancestral Vision) has
        # nothing to compare and never matches, not even ``mana={0}``:
        # that finds only cards whose cost is printed {0} (Ornithopter,
        # Memnite, Mox Amber). Until 2026-12-26 an empty cost was read as
        # {0}, so on the owner's real decks an Island or a Command Tower
        # filled "Permanent Castable for {C}" and the Hullbreaker Horror +
        # Sol Ring loop was counted in decks that cannot make it.
        want = tok.split("=", 1)[1].upper()
        if want.isdigit():
            want = "{" + want + "}"
        return lambda c: bool(_mana_cost(c)) and _mana_cost(c).upper() == want
    key, _, raw = tok.partition(":")
    key = key.lower()
    value = _unquote(raw).lower()
    if key in ("t", "type"):
        return lambda c: value in _type_line(c)
    if key in ("o", "oracle"):
        if raw.startswith("/"):
            raise Unsupported(tok)
        return lambda c: value in _oracle(c)
    if key in ("kw", "keyword"):
        def has_keyword(c: dict) -> bool:
            if not _has_field(c, "keywords"):
                raise Unknown(f"{c.get('name') or '?'}: no keywords in the snapshot")
            return any(str(k).lower() == value for k in (c.get("keywords") or []))
        return has_keyword
    if key in ("c", "color"):
        letters = set(value.upper())
        return lambda c: letters <= set(c.get("colors") or c.get("color_identity") or [])
    raise Unsupported(tok)


def compile_query(query: str) -> Callable[[dict], bool]:
    """Compile a (subset-of-)Scryfall query to a card predicate.

    Raises :class:`Unsupported` for any term outside the subset. The
    predicate raises :class:`Unknown` for a card whose snapshot lacks a
    field the answer depends on."""
    toks = _tokens(query)
    pos = 0

    def parse_or() -> Callable[[dict], bool]:
        nonlocal pos
        parts = [parse_and()]
        while pos < len(toks) and toks[pos].lower() == "or":
            pos += 1
            parts.append(parse_and())
        return parts[0] if len(parts) == 1 else (lambda c: _any(parts, c))

    def parse_and() -> Callable[[dict], bool]:
        nonlocal pos
        parts = []
        while pos < len(toks) and toks[pos] != ")" and toks[pos].lower() != "or":
            tok = toks[pos]
            if tok in ("(", "-("):
                pos += 1
                inner = parse_or()
                if pos >= len(toks) or toks[pos] != ")":
                    raise Unsupported("unbalanced parentheses")
                pos += 1
                parts.append(inner if tok == "(" else (lambda c, f=inner: not f(c)))
            else:
                pos += 1
                parts.append(_term(tok))
        if not parts:
            raise Unsupported("empty expression")
        return parts[0] if len(parts) == 1 else (lambda c: _all(parts, c))

    pred = parse_or()
    if pos != len(toks):
        raise Unsupported(f"unexpected {toks[pos]!r}")
    return pred


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #

def check_requirements(combo: dict, deck_names: Iterable[str],
                       lookup: CardLookup) -> dict:
    """``{"state": met|missing|unchecked|none, "details": [...]}`` for one
    combo against the deck's distinct card names.

    The combo's own named cards never satisfy its template (Sol Ring is
    itself "a permanent castable for {C}", and Hullbreaker Horror + Sol
    Ring still needs another one)."""
    requires = combo.get("requires") or []
    if not requires:
        return {"state": "none", "details": []}
    # Spellbook writes a double-faced card "A // B"; the deck holds "A".
    named = {str(n).lower() for n in combo.get("cards") or []}
    named |= {_front_name(n) for n in combo.get("cards") or []}
    candidates = [n for n in dict.fromkeys(deck_names)
                  if n.lower() not in named and _front_name(n) not in named]
    details: list[dict] = []
    state = "met"
    for req in requires:
        name = req.get("name") or "?"
        need = int(req.get("quantity") or 1)
        query = (req.get("query") or "").strip()
        if not query:
            details.append({"name": name, "state": "unchecked", "why": "no query"})
            state = "unchecked" if state == "met" else state
            continue
        try:
            pred = compile_query(query)
        except Unsupported as exc:
            details.append({"name": name, "state": "unchecked", "why": f"query term not supported ({exc})"})
            state = "unchecked" if state == "met" else state
            continue
        hits: list[str] = []
        unknown = 0
        for n in candidates:
            card = lookup(n)
            if not card:
                unknown += 1
                continue
            try:
                if pred(card):
                    hits.append(n)
            except Unknown:
                unknown += 1
        if len(hits) >= need:
            details.append({"name": name, "state": "met", "cards": hits[:need]})
        elif unknown:
            details.append({"name": name, "state": "unchecked", "why": f"{unknown} card(s) not readable in the oracle cache", "cards": hits})
            state = "unchecked" if state == "met" else state
        else:
            details.append({"name": name, "state": "missing", "need": need, "cards": hits})
            state = "missing"
    return {"state": state, "details": details}
