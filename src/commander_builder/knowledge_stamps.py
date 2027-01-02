"""Provenance stamps on knowledge-log rows: which bracket rules, which pilot.

WHY THIS MODULE (2026-12-20, owner decision BR-D1 + the sim-pilot ask).
Two facts about a row changed what its numbers mean without changing how
they are computed, so neither belongs in ``measurement_era`` (which marks
a change of measurement METHOD):

``bracket_rules_as_of``
    WotC's update of 2026-12-14 changed what the integers 3, 4 and 5 in
    the ``bracket`` column mean (old 4 = no restrictions, old 5 = cEDH
    only). The owner chose a separate stamp over a fifth era: new rows
    carry the rules version in force (``bracket_rules.RULES_AS_OF``);
    rows that predate the stamp keep NULL, which reads "before the update
    or unknown" and is never rewritten — the log lives only on the
    owner's PC and nobody can tell from here which meaning an old row's
    writer had in mind.

``sim_pilot``
    Which Forge build piloted the games behind the row: ``stock`` (the
    default jar), ``patched`` (``COMMANDER_BUILDER_FORGE_JAR`` set) or
    ``patched+ai`` (``COMMANDER_BUILDER_FORGE_AI=1`` as well; a list of fix
    names or ``COMMANDER_BUILDER_FORGE_AI_ONLY`` is spelled out in
    brackets, e.g. ``patched+ai(commander,engines; only=[USER])``).
    Since 2026-12-30 the stamp says what RAN, not what the environment
    asked for: "patched" means the jar the launcher uses holds the patch
    classes (``jar_is_patched``), so the AI variable with a stock jar is
    ``stock`` (Java ignores ``-Dcb.ai`` there) and a patched build laid
    out as ``vendor/forge`` is ``patched`` without the jar variable; the
    fix names are written in sorted order; and ``only=`` is dropped when
    the launches of this process seated no deck the text matches (the
    fixes then applied to nobody: ``patched``). Stamps written before
    that date are read unchanged; ``canonical_sim_pilot`` gives the
    sorted spelling so old and new rows of one pilot pool. The owner
    asked whether sims run before the AI fixes are still useful; they
    are, as long as they stay distinguishable from sims run on the
    improved AI. NULL = the row predates the stamp, i.e. stock.

Both are stamped by ``Iteration.to_row`` (every writer goes through
``record_iteration``) and read by the helpers below, which every pooled
surface uses to SAY when a figure mixes stamps instead of silently
pooling. Nothing here changes an existing number.

The environment variables are read directly, not through
``forge_runner``: the stamp must not depend on a sim module importing
cleanly, and the names are the launch contract, not an implementation
detail. (Locating the jar does go through ``forge_runner``, inside a
try: when that fails the environment alone decides, as before.)

Core-layer module: no web imports, no network.
"""
from __future__ import annotations

import os
import threading
import zipfile
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Iterable, Mapping, Optional

from .bracket_rules import RULES_AS_OF

#: Pass as ``Iteration(bracket_rules_as_of=UNSTAMPED)`` (or ``sim_pilot=``)
#: to say "store NULL — do not work it out". ``None`` means "you work it
#: out" (same convention as ``measurement_era``); an importer replaying
#: someone else's rows needs the other answer, because this process's
#: clock and environment describe THIS process, not the rows' origin.
UNSTAMPED = ""

#: Label used for NULL in every count this module returns.
UNSTAMPED_LABEL = "unstamped"

SIM_PILOT_STOCK = "stock"
SIM_PILOT_PATCHED = "patched"
SIM_PILOT_PATCHED_AI = "patched+ai"
SIM_PILOTS = (SIM_PILOT_STOCK, SIM_PILOT_PATCHED, SIM_PILOT_PATCHED_AI)

FORGE_JAR_ENV = "COMMANDER_BUILDER_FORGE_JAR"
FORGE_AI_ENV = "COMMANDER_BUILDER_FORGE_AI"
FORGE_AI_ONLY_ENV = "COMMANDER_BUILDER_FORGE_AI_ONLY"
_TRUTHY = ("1", "true", "yes", "on")
_FALSY = ("", "0", "false", "no", "off")

#: Brackets whose meaning the 2026-12-14 update changed.
REDEFINED_BRACKETS = (3, 4, 5)

STAMP_COLUMNS = ("bracket_rules_as_of", "sim_pilot")


#: Class the patch series adds (forge-patches/0003); a jar without it is
#: stock Forge and ignores ``-Dcb.ai`` / ``-Dcb.flow``.
PATCH_MARKER_CLASS = "forge/ai/CbAi.class"
_JAR_PATCHED_CACHE: dict = {}


def jar_is_patched(jar) -> Optional[bool]:
    """True when the Forge jar at ``jar`` holds the patch classes, False
    when it does not, None when the file cannot be read as a jar."""
    try:
        path = Path(jar)
        stat = path.stat()
    except (OSError, TypeError, ValueError):
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _JAR_PATCHED_CACHE:
        try:
            with zipfile.ZipFile(path) as zf:
                try:
                    zf.getinfo(PATCH_MARKER_CLASS)
                    found: Optional[bool] = True
                except KeyError:
                    found = False
        except (OSError, zipfile.BadZipFile):
            found = None
        _JAR_PATCHED_CACHE[key] = found
    return _JAR_PATCHED_CACHE[key]


# What the Forge launches of THIS process looked like, noted by
# ``forge_runner.ForgeRunner.run`` (2026-12-30). The stamp of a row written
# by a process that ran the games is taken from here, not from what the
# environment asked for.
_LAUNCH_MU = threading.Lock()
_LAUNCHES = {"count": 0, "known": 0, "patched": 0, "only_matched": 0}


def note_forge_launch(*, jar_patched: Optional[bool], only_matched: bool) -> None:
    """Record one Forge launch: was the jar a patched one, and (with
    ``COMMANDER_BUILDER_FORGE_AI_ONLY`` set) did its text match the name
    of any seated player. Never raises."""
    with _LAUNCH_MU:
        _LAUNCHES["count"] += 1
        # An unreadable jar (None) says nothing about the build.
        _LAUNCHES["known"] += 0 if jar_patched is None else 1
        _LAUNCHES["patched"] += 1 if jar_patched else 0
        _LAUNCHES["only_matched"] += 1 if only_matched else 0


def reset_forge_launches() -> None:
    """Forget the noted launches (tests)."""
    with _LAUNCH_MU:
        for key in _LAUNCHES:
            _LAUNCHES[key] = 0


def _located_jar_patched() -> Optional[bool]:
    """Is the jar the launcher would use a patched one? None = unknown
    (Forge not installed here, or the sim modules cannot be imported)."""
    try:
        from .forge_runner import ForgeRunner

        return jar_is_patched(ForgeRunner.locate().forge_jar)
    except Exception:  # noqa: BLE001 - a stamp must never sink a write
        return None


def ai_fix_detail(raw: str) -> str:
    """The fix-name list of an AI switch value in its stored spelling:
    names lower-cased, each once, sorted ("engines,commander" and
    "commander,engines" are the same pilot)."""
    names = {n for n in str(raw or "").lower().replace(" ", "").split(",") if n}
    return ",".join(sorted(names))


def current_sim_pilot(env: Optional[Mapping[str, str]] = None, *,
                      jar_patched: Optional[bool] = None,
                      only_matched: Optional[bool] = None) -> str:
    """The pilot behind this process's Forge games.

    With no arguments (a live writer) the answer comes from what ran:
    the launches noted by ``forge_runner`` in this process, else the jar
    the launcher would use. ``jar_patched`` / ``only_matched`` state those
    facts directly. With only an ``env`` mapping given (no launch facts)
    the jar variable stands for "patched", as it did before 2026-12-30.

    * a jar without the patch is ``stock`` whatever the AI variable says
      (Java ignores ``-Dcb.ai`` there);
    * fix names are stored sorted;
    * ``only=`` is claimed only when the text matched a seated player
      (``only_matched`` False: the fixes applied to nobody -> ``patched``).
    """
    live = env is None
    env = os.environ if env is None else env
    raw = str(env.get(FORGE_AI_ENV) or "").strip().lower().replace(" ", "")
    only = str(env.get(FORGE_AI_ONLY_ENV) or "").strip()
    if live:
        with _LAUNCH_MU:
            noted = dict(_LAUNCHES)
        if jar_patched is None:
            jar_patched = (noted["patched"] > 0 if noted["known"]
                           else _located_jar_patched())
        if only_matched is None and only and noted["count"]:
            only_matched = noted["only_matched"] > 0
    if jar_patched is None:
        # Unknown jar: the jar variable, or the AI switch (which the
        # launcher passes on its own), stands for a patched build.
        jar_patched = (bool(str(env.get(FORGE_JAR_ENV) or "").strip())
                       or raw not in _FALSY)
    if not jar_patched:
        return SIM_PILOT_STOCK
    if raw in _FALSY:
        return SIM_PILOT_PATCHED
    if only and only_matched is False:
        return SIM_PILOT_PATCHED
    # A subset of the fixes, or fixes limited to some seats, is a different
    # pilot from "every fix, every seat": say which, so the rows never pool
    # silently. (A malformed value never gets here on a real run:
    # forge_runner.ai_fixes_flag raises before a game is played.)
    detail = []
    if raw not in _TRUTHY:
        detail.append(ai_fix_detail(raw))
    if only:
        detail.append(f"only={only}")
    if detail:
        return f"{SIM_PILOT_PATCHED_AI}({'; '.join(detail)})"
    return SIM_PILOT_PATCHED_AI


def canonical_sim_pilot(stamp):
    """A stored ``sim_pilot`` value with its fix names sorted, so a row
    stamped ``patched+ai(engines,commander)`` before 2026-12-30 reads as
    the same pilot as ``patched+ai(commander,engines)``. Anything else
    (None, ``stock``, an unknown spelling) is returned unchanged."""
    text = str(stamp or "")
    prefix = SIM_PILOT_PATCHED_AI + "("
    if not (text.startswith(prefix) and text.endswith(")")):
        return stamp
    parts = [part.strip() for part in text[len(prefix):-1].split(";")]
    if parts and parts[0] and not parts[0].startswith("only="):
        parts[0] = ai_fix_detail(parts[0])
    return f"{prefix}{'; '.join(parts)})"


def bracket_rules_stamp_for(created_at: Optional[str]) -> Optional[str]:
    """The rules version to stamp on a row created at ``created_at``.

    ``RULES_AS_OF`` from its effective date on; None for an earlier or
    unparseable timestamp. A backdated row (a seed, a replayed export)
    is therefore never labelled with rules that did not exist when it
    was measured.
    """
    try:
        day = date.fromisoformat(str(created_at or "")[:10])
    except ValueError:
        return None
    return RULES_AS_OF if day >= date.fromisoformat(RULES_AS_OF) else None


def stamp_row(row: dict, *, live: bool) -> None:
    """Fill the two stamp columns of an insert-ready ``row`` in place.

    ``live`` is True when the writer left ``created_at`` to the log —
    the row describes work this process just did, so its environment is
    the pilot. A caller-dated row gets a pilot only if the caller named
    one. ``UNSTAMPED`` always stores NULL.
    """
    rules = row.get("bracket_rules_as_of")
    if rules is None:
        rules = bracket_rules_stamp_for(row.get("created_at"))
    row["bracket_rules_as_of"] = rules or None
    pilot = row.get("sim_pilot")
    if pilot is None and live:
        pilot = current_sim_pilot()
    row["sim_pilot"] = pilot or None


def soak_row_stamps() -> dict:
    """The stamps a soak JSONL row carries (a sim that just ran here)."""
    return {"bracket_rules_as_of": RULES_AS_OF,
            "sim_pilot": current_sim_pilot()}


def carried_stamps(source: Mapping) -> dict:
    """``Iteration`` keyword arguments for a row replayed from elsewhere
    (an export, a soak JSONL line): exactly what the source carries, and
    ``UNSTAMPED`` for what it does not — never this process's own."""
    return {col: (source.get(col) or UNSTAMPED) for col in STAMP_COLUMNS}


def migrate_add_stamps(conn) -> None:
    """Schema v4 -> v5: add the two stamp columns. Check-then-add, like
    every earlier migration, so re-running ``init_db`` is a no-op.

    NO BACKFILL, on purpose (owner decision BR-D1, 2026-12-20). Unlike
    ``measurement_era``, neither stamp can be derived from a row: the
    writer's reading of "Bracket 4" and the jar that ran are not in it.
    Existing rows keep NULL in both columns for good.
    """
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(iterations)")}
    for col in STAMP_COLUMNS:
        if col not in cols:
            conn.execute(f"ALTER TABLE iterations ADD COLUMN {col} TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_iterations_sim_pilot "
        "ON iterations(sim_pilot)"
    )


# ---------------------------------------------------------------------------
# Reading: counts by stamp, and the sentence that says a figure is mixed
# ---------------------------------------------------------------------------

def _label(value) -> str:
    return str(value) if value else UNSTAMPED_LABEL


def summarize(rows: Iterable[Mapping]) -> dict:
    """Counts by stamp over ``rows`` (mappings with ``bracket``,
    ``bracket_rules_as_of``, ``sim_pilot``; missing keys read as NULL).

    ``mixes_bracket_rules`` is True only when a REDEFINED bracket (3-5)
    holds both stamped and unstamped rows — Brackets 1 and 2 mean what
    they always did, so pooling them across the update is sound.
    ``mixes_sim_pilots`` treats NULL as ``stock`` (that is what NULL
    means) and is True when more than one pilot is present.
    """
    by_rules: Counter = Counter()
    by_pilot: Counter = Counter()
    per_bracket: dict[int, Counter] = {}
    pilots: set[str] = set()
    for row in rows:
        rules = _label(row.get("bracket_rules_as_of"))
        pilot = _label(canonical_sim_pilot(row.get("sim_pilot")))
        by_rules[rules] += 1
        by_pilot[pilot] += 1
        pilots.add(SIM_PILOT_STOCK if pilot == UNSTAMPED_LABEL else pilot)
        try:
            bracket = int(row.get("bracket"))
        except (TypeError, ValueError):
            continue
        if bracket in REDEFINED_BRACKETS:
            per_bracket.setdefault(bracket, Counter())[rules] += 1
    mixed_brackets = sorted(b for b, c in per_bracket.items() if len(c) > 1)
    out = {
        "by_bracket_rules": dict(by_rules),
        "by_sim_pilot": dict(by_pilot),
        "by_bracket_rules_per_bracket": {
            str(b): dict(c) for b, c in sorted(per_bracket.items())
        },
        "mixed_brackets": mixed_brackets,
        "mixes_bracket_rules": bool(mixed_brackets),
        "mixes_sim_pilots": len(pilots) > 1,
    }
    out["notes"] = mix_notes(out)
    return out


def _counts_text(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"


def mix_notes(summary: Mapping) -> list[str]:
    """Plain sentences for a reader of a pooled figure; empty when the
    figure does not mix anything."""
    notes: list[str] = []
    if summary.get("mixes_bracket_rules"):
        per = summary.get("by_bracket_rules_per_bracket") or {}
        detail = "; ".join(
            f"B{b}: {_counts_text(per.get(str(b), {}))}"
            for b in summary.get("mixed_brackets") or []
        )
        notes.append(
            f"mixes bracket rules: {detail} - an unstamped Bracket 3/4/5 "
            f"row was tagged before the {RULES_AS_OF} update (or its "
            f"rules are unknown), so per-bracket figures pool two "
            f"meanings of the number"
        )
    if summary.get("mixes_sim_pilots"):
        notes.append(
            f"mixes sim pilots: {_counts_text(summary.get('by_sim_pilot') or {})} "
            f"- unstamped rows are stock Forge from before pilots were "
            f"recorded; games piloted by different builds are different "
            f"instruments, read results per pilot"
        )
    return notes


def status_lines(summary: Mapping) -> list[str]:
    """The ``commander-status`` lines: one per stamp, plus any mix note."""
    lines = [
        f"bracket rules: {_counts_text(summary.get('by_bracket_rules') or {})}"
        f"   (unstamped = before {RULES_AS_OF} or unknown)",
        f"sim pilot: {_counts_text(summary.get('by_sim_pilot') or {})}"
        f"   (unstamped = stock, before pilots were recorded)",
    ]
    lines += [f"NOTE: {n}" for n in summary.get("notes") or []]
    return lines


def stamp_summary(
    db_path: Optional[Path] = None, *, deck_ids: Optional[Iterable[str]] = None,
) -> dict:
    """``summarize`` over the knowledge log (optionally only some decks)."""
    from .knowledge_log import _connect_ready, _resolve_db_path, init_db

    path = _resolve_db_path(db_path)
    sql = "SELECT bracket, bracket_rules_as_of, sim_pilot FROM iterations"
    params: list = []
    if deck_ids is not None:
        ids = list(deck_ids)
        if not ids:
            init_db(path)  # nothing to read; the log is still set up
            return summarize([])
        sql += f" WHERE deck_id IN ({','.join('?' for _ in ids)})"
        params = ids
    # Schema setup and the read share one connection (see _connect_ready).
    with _connect_ready(path) as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    return summarize(rows)


def split_by(rows: Iterable[Mapping], column: str) -> dict[str, list]:
    """Group ``rows`` by one stamp column (NULL under ``unstamped``)."""
    out: dict[str, list] = {}
    for row in rows:
        value = row.get(column)
        if column == "sim_pilot":
            value = canonical_sim_pilot(value)
        out.setdefault(_label(value), []).append(row)
    return out
