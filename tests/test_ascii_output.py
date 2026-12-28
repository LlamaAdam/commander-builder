"""Text the tool prints, writes or returns is plain ASCII.

The owner's rule: no em dash, en dash or curly quote in anything the tool
prints, writes to a file or report, returns in an API/JSON message, shows
in the UI or sends to a language model. A Windows console (cp1252) also
raises UnicodeEncodeError on arrows, check marks and similar symbols, so
the rule enforced here is the simple one: a string literal holds ASCII
only.

What is scanned: every string literal in ``src/commander_builder/**/*.py``
and ``scripts/*.py`` (``scripts/experiments`` is not part of the tool).
Docstrings are skipped, except a module docstring that the file hands to
argparse (``description=__doc__``): that one is printed by ``--help``.
Comments are never scanned.

A non-ASCII character that is DATA stays: a card type line really reads
"Creature <em dash> Human" in Scryfall data, and a normalisation table has
to name the character it replaces. Each such file is in ``ALLOWED`` with
the characters it may hold, how many, and why. A new entry needs the same
three things.
"""
from __future__ import annotations

import io
import tokenize
import unicodedata
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "src" / "commander_builder"
SCRIPTS = REPO / "scripts"

EM_DASH = "\u2014"
BULLET = "\u2022"
MINUS = "\u2212"
BOM = "\ufeff"
LEFT_QUOTE = "\u2018"
RIGHT_QUOTE = "\u2019"
REVERSED_QUOTE = "\u201b"
ELLIPSIS = "\u2026"
GREATER_EQUAL = "\u2265"
ALPHA = "\u03b1"

TYPE_LINE = ("splits or matches a card type line, which uses a real em dash "
             "in Scryfall and Forge data")

#: file -> (characters it may hold, how many in total, why they are data).
ALLOWED: dict[str, tuple[str, int, str]] = {
    "src/commander_builder/_advisor_heuristic.py": (EM_DASH, 3, TYPE_LINE),
    "src/commander_builder/archetype.py": (EM_DASH, 2, TYPE_LINE),
    "src/commander_builder/deck_dashboard.py": (EM_DASH, 2, TYPE_LINE),
    "src/commander_builder/corpus_themes.py": (EM_DASH, 1, TYPE_LINE),
    "src/commander_builder/commander_reading.py": (
        EM_DASH, 5,
        "parses oracle text and type lines: ability-word prefixes "
        "('Landfall <em dash> ...'), keyword-cost lines and the type line"),
    "src/commander_builder/goldfish.py": (
        EM_DASH, 1, "regex over oracle text (Spree cost lines)"),
    "src/commander_builder/staples.py": (
        EM_DASH, 1, "regex over oracle text ('ward <em dash> cost')"),
    "src/commander_builder/game_changers.py": (
        EM_DASH + BULLET, 2,
        "filter that rejects scraped page text which is not a card name"),
    "src/commander_builder/premade_import.py": (
        EM_DASH, 1,
        "regex that still reads the DisplayName= line of deck files "
        "written before the importer switched to a hyphen"),
    "src/commander_builder/deck_legality.py": (
        LEFT_QUOTE + RIGHT_QUOTE, 2,
        "normalisation: maps curly apostrophes in card names to ASCII"),
    "src/commander_builder/forge_cards_loader.py": (
        LEFT_QUOTE + RIGHT_QUOTE + REVERSED_QUOTE, 3,
        "normalisation: regex that folds apostrophe variants in Forge "
        "card names"),
    "src/commander_builder/oracle_diff.py": (
        MINUS, 1,
        "normalisation: the Unicode minus Scryfall uses in loyalty costs"),
    "src/commander_builder/collection.py": (
        BOM, 1, "strips a byte-order mark from a pasted collection line"),
    "src/commander_builder/web/_helpers.py": (
        GREATER_EQUAL + ALPHA, 3,
        "verdict reason shown in the browser only, never printed to a "
        "console; neither a dash nor a quote"),
    "src/commander_builder/web/routes_audit.py": (
        ELLIPSIS, 1,
        "API-key hint shown in the browser only, never printed to a "
        "console; neither a dash nor a quote"),
    # Not data: these two files were being edited on another branch when
    # the rest was cleaned (2026-12-28). Clean them and delete the entries.
    "src/commander_builder/pool_curator.py": (
        EM_DASH, 6, "PENDING CLEANUP: printed messages, edited elsewhere"),
    "scripts/soak_pool.py": (
        EM_DASH, 3, "PENDING CLEANUP: argparse help, edited elsewhere"),
}

_STRING_TYPES = {tokenize.STRING}
if hasattr(tokenize, "FSTRING_MIDDLE"):  # Python 3.12+ splits f-strings
    _STRING_TYPES.add(tokenize.FSTRING_MIDDLE)
_FILLER = (tokenize.NL, tokenize.COMMENT)
_STATEMENT_EDGE = (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
                   tokenize.ENCODING)


def _source_files() -> list[Path]:
    return sorted(PACKAGE.rglob("*.py")) + sorted(SCRIPTS.glob("*.py"))


def _is_docstring(tokens: list[tokenize.TokenInfo], index: int) -> bool:
    """A string that is a whole statement by itself (a docstring)."""
    before = index - 1
    while before >= 0 and tokens[before].type in _FILLER:
        before -= 1
    after = index + 1
    while after < len(tokens) and tokens[after].type in _FILLER:
        after += 1
    starts = before < 0 or tokens[before].type in _STATEMENT_EDGE
    ends = (after >= len(tokens)
            or tokens[after].type in (tokenize.NEWLINE, tokenize.ENDMARKER))
    return starts and ends


def _non_ascii_in_literals(source: str) -> list[tuple[int, str]]:
    """(line, character) for each non-ASCII character in a scanned literal."""
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    prints_module_docstring = "__doc__" in source
    found: list[tuple[int, str]] = []
    seen_code = False
    for index, token in enumerate(tokens):
        if token.type not in _STRING_TYPES:
            if token.type not in _FILLER and token.type != tokenize.ENCODING:
                seen_code = True
            continue
        is_module_docstring = not seen_code
        seen_code = True
        if token.string.isascii():
            continue
        if token.type == tokenize.STRING and _is_docstring(tokens, index):
            if not (is_module_docstring and prints_module_docstring):
                continue
        line = token.start[0]
        for char in token.string:
            if char == "\n":
                line += 1
            elif not char.isascii():
                found.append((line, char))
    return found


def _describe(char: str) -> str:
    return f"U+{ord(char):04X} {unicodedata.name(char, 'UNNAMED')}"


def test_string_literals_are_ascii_unless_allow_listed():
    problems: list[str] = []
    for path in _source_files():
        rel = path.relative_to(REPO).as_posix()
        found = _non_ascii_in_literals(path.read_text(encoding="utf-8"))
        if not found:
            continue
        allowed_chars, allowed_count, _reason = ALLOWED.get(rel, ("", 0, ""))
        unexpected = [(line, char) for line, char in found
                      if char not in allowed_chars]
        for line, char in unexpected:
            problems.append(f"{rel}:{line}: {_describe(char)}")
        if not unexpected and len(found) > allowed_count:
            lines = ", ".join(str(line) for line, _char in found)
            problems.append(
                f"{rel}: {len(found)} allow-listed character(s) on lines "
                f"{lines}, but ALLOWED permits {allowed_count}: a new one "
                f"was added")
    assert not problems, (
        "non-ASCII text in a string literal. Printed, written and returned "
        "text is plain ASCII: use ' - ', '-', '->', '...' and straight "
        "quotes. If the character is card data or a parsing pattern, add "
        "the file to ALLOWED with a reason.\n  " + "\n  ".join(problems))


def test_allow_list_names_real_files_and_gives_reasons():
    for rel, (chars, count, reason) in ALLOWED.items():
        assert (REPO / rel).is_file(), f"ALLOWED names a missing file: {rel}"
        assert chars and count > 0 and reason.strip(), rel
        assert not chars.isascii(), rel


def test_scanner_sees_literals_and_skips_docstrings_and_comments():
    dash = EM_DASH
    source = (
        f'"""Module docstring {dash} skipped."""\n'
        f"# comment {dash} skipped\n"
        "def f(x):\n"
        f'    """Function docstring {dash} skipped."""\n'
        f'    print("plain {dash} literal")\n'
        f'    return f"formatted {{x}} {dash} literal"\n'
    )
    assert _non_ascii_in_literals(source) == [(5, dash), (6, dash)]


def test_scanner_reads_a_module_docstring_that_argparse_prints():
    dash = EM_DASH
    source = (
        f'"""Usage text {dash} printed by --help."""\n'
        "import argparse\n"
        "parser = argparse.ArgumentParser(description=__doc__)\n"
    )
    assert _non_ascii_in_literals(source) == [(1, dash)]
