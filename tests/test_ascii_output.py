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
import re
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
    "src/commander_builder/web/routes_audit.py": (
        ELLIPSIS, 1,
        "API-key hint shown in the browser only, never printed to a "
        "console; neither a dash nor a quote"),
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


# ---------------------------------------------------------------------------
# The web page: static JavaScript and the HTML template.
#
# The Python scan above never saw the browser code, so two escapes
# (an em dash and an en dash written as \uXXXX in app.js) reached the
# deck verdict panel. Scanned here: everything in the static *.js files
# and in the templates that is not a comment, i.e. code and string
# literals; outside a comment a non-ASCII character can only be in a
# string, a template literal or a regex. Both spellings are caught: the
# character itself and its \uXXXX / \u{...} escape.
#
# What is banned (2027-01-01, the owner's ASCII rule applied to the page):
# EVERY non-ASCII character, literal or escaped. The page used to keep
# middle dots, ellipsis characters, check and cross marks, warning
# signs, stars, triangles, a delta, a one-glyph ">=" and multiplication
# signs; they are now " - ", "...", "OK", "x", "!", "*", "up"/"down",
# "delta", ">=" and "x". ``PAGE_ALLOWED`` is the same allow-list
# mechanism as ``ALLOWED`` above, for a character that truly cannot
# change (card data, a parsing pattern): file -> (characters, how many,
# why). It is empty: nothing on the page needs one today.
# ---------------------------------------------------------------------------
WEB = PACKAGE / "web"
STATIC_JS = WEB / "static"
TEMPLATES = WEB / "templates"

_BANNED_SINGLE = {
    0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015,   # hyphens and dashes
    0x2018, 0x2019, 0x201A, 0x201B,                   # single curly quotes
    0x201C, 0x201D, 0x201E, 0x201F,                   # double curly quotes
}
_JS_ESCAPE = re.compile(r"\\u\{([0-9a-fA-F]{1,6})\}|\\u([0-9a-fA-F]{4})")
_HTML_ENTITY = re.compile(r"&#[xX]([0-9a-fA-F]+);|&#([0-9]+);")


#: file (repo-relative) -> (characters it may hold, how many in total,
#: why they cannot be ASCII). Same contract as ``ALLOWED``.
PAGE_ALLOWED: dict[str, tuple[str, int, str]] = {}


def _is_banned_in_page_text(codepoint: int) -> bool:
    """Every non-ASCII code point is banned in page text. The dash, quote
    and arrow sets the scan started with are a subset (``_BANNED_SINGLE``
    is kept so the scanner's own test can name them)."""
    return codepoint > 0x7F or codepoint in _BANNED_SINGLE


def _strip_js_comments(source: str) -> str:
    """``source`` with // and /* */ comments blanked, line count kept.

    Knows string and template literals (so "https://..." is not a
    comment) and ``${...}`` inside a template. It does not know regex
    literals: a ``//`` inside one would hide the rest of that line, which
    can only make this scan miss something, never flag something.
    """
    out: list[str] = []
    stack: list[str] = []
    state = ""
    i, n = 0, len(source)
    while i < n:
        char, pair = source[i], source[i:i + 2]
        if not state:
            if pair == "//":
                end = source.find("\n", i)
                i = n if end < 0 else end
                continue
            if pair == "/*":
                end = source.find("*/", i + 2)
                end = n if end < 0 else end + 2
                out.append("\n" * source.count("\n", i, end))
                i = end
                continue
            if char in "'\"`":
                state = char
            elif char == "}" and stack:
                state = stack.pop()
            out.append(char)
            i += 1
            continue
        if char == "\\":
            out.append(pair)
            i += 2
            continue
        if state == "`" and pair == "${":
            stack.append(state)
            state = ""
            out.append(pair)
            i += 2
            continue
        if char == state or (char == "\n" and state != "`"):
            state = ""
        out.append(char)
        i += 1
    return "".join(out)


def _strip_html_comments(source: str) -> str:
    return re.sub(
        r"<!--.*?-->", lambda m: "\n" * m.group(0).count("\n"), source,
        flags=re.S)


def _banned_in_page_text(text: str, escapes: re.Pattern) -> list[tuple[int, str]]:
    """(line, description) for each banned character or escape in ``text``."""
    return [(number, what)
            for number, _char, what in _page_text_hits(text, escapes)]


def _page_text_hits(
    text: str, escapes: re.Pattern,
) -> list[tuple[int, str, str]]:
    """(line, character, description) for each banned character or
    escape in ``text``."""
    found: list[tuple[int, str, str]] = []
    for number, line in enumerate(text.split("\n"), 1):
        for char in line:
            if not char.isascii() and _is_banned_in_page_text(ord(char)):
                found.append((number, char, _describe(char)))
        for match in escapes.finditer(line):
            digits = next(g for g in match.groups() if g)
            base = 10 if match.re is _HTML_ENTITY and match.group(2) else 16
            codepoint = int(digits, base)
            if _is_banned_in_page_text(codepoint):
                char = chr(codepoint)
                found.append(
                    (number, char, f"{match.group(0)} ({_describe(char)})"))
    return found


def _page_sources() -> list[tuple[Path, str, re.Pattern]]:
    sources = []
    for path in sorted(STATIC_JS.glob("*.js")):
        sources.append((
            path, _strip_js_comments(path.read_text(encoding="utf-8")),
            _JS_ESCAPE))
    for path in sorted(TEMPLATES.glob("*.html")):
        sources.append((
            path, _strip_html_comments(path.read_text(encoding="utf-8")),
            _HTML_ENTITY))
    return sources


def test_page_text_is_ascii_unless_allow_listed():
    sources = _page_sources()
    assert len(sources) >= 2, "no static JS or template found to scan"
    problems: list[str] = []
    for path, text, escapes in sources:
        rel = path.relative_to(REPO).as_posix()
        hits = _page_text_hits(text, escapes)
        if not hits:
            continue
        allowed_chars, allowed_count, _reason = PAGE_ALLOWED.get(
            rel, ("", 0, ""))
        unexpected = [h for h in hits if h[1] not in allowed_chars]
        for line, _char, what in unexpected:
            problems.append(f"{rel}:{line}: {what}")
        if not unexpected and len(hits) > allowed_count:
            problems.append(
                f"{rel}: {len(hits)} allow-listed character(s), but "
                f"PAGE_ALLOWED permits {allowed_count}: a new one was added")
    assert not problems, (
        "non-ASCII character in text the page shows (literal or escaped). "
        "Use ' - ', '...', 'OK', 'x', '!', '*', '>=', '->' and straight "
        "quotes, and no emoji. If the character truly cannot change, add "
        "the file to PAGE_ALLOWED with a reason.\n  "
        + "\n  ".join(problems))


def test_page_allow_list_names_real_files_and_gives_reasons():
    for rel, (chars, count, reason) in PAGE_ALLOWED.items():
        assert (REPO / rel).is_file(), f"PAGE_ALLOWED names a missing file: {rel}"
        assert chars and count > 0 and reason.strip(), rel
        assert not chars.isascii(), rel


def test_page_scanner_bans_every_non_ascii_symbol_the_page_used_to_show():
    """Middle dot, ellipsis, check, cross, warning sign, star, triangles,
    delta, one-glyph >=, multiplication sign, alpha: literal or escaped."""
    symbols = ("\u00b7\u2026\u2713\u2717\u26a0\u2605\u25b2\u25bc"
               "\u0394\u2265\u00d7\u03b1")
    for char in symbols:
        found = _banned_in_page_text(
            _strip_js_comments(f'const a = "x {char} y";\n'), _JS_ESCAPE)
        assert [line for line, _what in found] == [1], _describe(char)
        escaped = f'const a = "x \\u{ord(char):04x} y";\n'
        found = _banned_in_page_text(
            _strip_js_comments(escaped), _JS_ESCAPE)
        assert [line for line, _what in found] == [1], _describe(char)
    assert _banned_in_page_text(
        _strip_js_comments('const ok = "a - b ... OK x ! * >= x";\n'),
        _JS_ESCAPE) == []
    assert _banned_in_page_text("<p>&#9776; &#xb7;</p>\n", _HTML_ENTITY) != []


def test_page_scanner_catches_literals_and_escapes_and_skips_comments():
    dash, arrow = EM_DASH, "\u2192"
    source = (
        f"// comment {dash} skipped\n"
        f"/* block {arrow}\n   still skipped {dash} */\n"
        f'const a = "literal {dash}";\n'
        'const b = "escaped \\u2013 dash";\n'
        f"const c = `template ${{x}} {arrow} text`;\n"
        'const url = "https://example.test/x"; // trailing \\u2014 comment\n'
        'const ok = "a - b and ... are plain ASCII";\n'
    )
    found = _banned_in_page_text(_strip_js_comments(source), _JS_ESCAPE)
    assert [line for line, _what in found] == [4, 5, 6]
    html = f"<!-- note {dash} -->\n<p>shown {arrow}</p>\n<p>&#8212; &#x2192;</p>\n"
    found = _banned_in_page_text(_strip_html_comments(html), _HTML_ENTITY)
    assert [line for line, _what in found] == [2, 3, 3]
