"""One arm of a flow measurement on the patched Forge (2026-12-20).

WHY a shared script: the AI fixes in forge-patches/ are only worth shipping
if real games show them move their own number, and a before/after is only
honest when both arms run the SAME jar, decks, seats and RNG seeds and
differ in the AI switch alone. This plays N games of one deck against the
three filler seats `sim-flow.yml` uses, in seeded batches, and prints

  - `commander-flow`'s report (the instrument),
  - one `ARM-SUMMARY {json}` line (the numbers a before/after table needs),
  - a few raw `Flow:` / `AiDecision:` / stderr-marker lines of the first
    batch, because job logs are the only output every reader can fetch and
    the offline test fixtures are cut from them.

The AI switch is the environment (`COMMANDER_BUILDER_FORGE_AI`), exactly as
any other caller of `forge_runner` would set it.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from commander_builder import flow_report
from commander_builder.bootstrap import ensure_forge_profile
from commander_builder.dck_meta import rewrite_name
from commander_builder.forge_runner import FORGE_AI_ENV, FORGE_AI_ONLY_ENV, ForgeRunner

# Filler seats: two real fixture lists (Muxus goblins twice, Ezuri elves
# once) -- not a curated bracket pool; say so with the result.
FILLERS = [("Filler Muxus 1 [B3]", "tests/fixtures/e2e_walkthrough_muxus.dck"),
           ("Filler Ezuri 1 [B3]", "tests/fixtures/e2e_walkthrough_green.dck"),
           ("Filler Muxus 2 [B3]", "tests/fixtures/e2e_walkthrough_muxus.dck")]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deck", required=True, type=Path)
    ap.add_argument("--games", type=int, default=24)
    ap.add_argument("--batch", type=int, default=8,
                    help="games per Forge start, so one start-up exit or one game that never "
                         "ends (the batch is cut off after 150 s per game) cannot lose the lot")
    ap.add_argument("--seed-base", type=int, default=20261220,
                    help="batch i runs with seed base+i; the same base gives every arm the same shuffles")
    ap.add_argument("--label", default="")
    ap.add_argument("--max-cards", type=int, default=110)
    ap.add_argument("--samples", type=int, default=0,
                    help="raw log lines of each kind to print from the first batch")
    args = ap.parse_args()

    runner = ForgeRunner.locate()
    ensure_forge_profile(runner.forge_dir)
    dest = runner.forge_dir / "userdata" / "decks" / "commander"
    dest.mkdir(parents=True, exist_ok=True)
    decks = []
    for stem, src in [(args.deck.stem, str(args.deck)), *FILLERS]:
        (dest / f"{stem}.dck").write_text(
            rewrite_name(Path(src).read_text(encoding="utf-8"), stem), encoding="utf-8")
        decks.append(f"{stem}.dck")

    ai = os.environ.get(FORGE_AI_ENV, "") or "off"
    only = os.environ.get(FORGE_AI_ONLY_ENV, "")
    if only and ai not in ("off", "0"):
        ai += f" only={only}"
    # The flow report's "uses" column counts a card's activations on the
    # deck's OWN turns. An instant-speed ability used on another player's
    # turn is not in it, so every activation in the log is counted here too.
    me_stack = f"Add To Stack: Ai(1)-{args.deck.stem} activated "
    activated: dict[str, int] = {}
    # The turn planner (fix "plan") logs one AiPlan line per planned decision.
    me_plan = f'"player":"Ai(1)-{args.deck.stem}"'
    plans = {"planned": 0, "changed": 0, "waited": 0}
    print(f"arm label={args.label!r} deck={args.deck.stem!r} ai={ai} games={args.games} "
          f"batch={args.batch} seed_base={args.seed_base}", flush=True)
    logs = []
    batches = max(1, -(-args.games // args.batch))
    for i in range(batches):
        n = min(args.batch, args.games - i * args.batch)
        res = runner.run(deck_filenames=decks, num_games=n, timeout_sec=n * 360,
                         keep_partial_output=True, seed=args.seed_base + i)
        lines = res.stdout.splitlines()
        print(f"batch {i + 1}: seed={args.seed_base + i} returncode={res.returncode} "
              f"timed_out={res.timed_out} games={sum(1 for l in lines if l.startswith('Game Result:'))} "
              f"flow_lines={sum(1 for l in lines if l.startswith('Flow: '))} "
              f"decision_lines={sum(1 for l in lines if l.startswith('AiDecision: '))} "
              f"sec={res.duration_sec:.0f}", flush=True)
        logs.append(res.stdout)
        for l in lines:
            if l.startswith(me_stack):
                card = l[len(me_stack):].split(" targeting ")[0].strip()
                activated[card] = activated.get(card, 0) + 1
            elif l.startswith("AiPlan: ") and me_plan in l:
                plans["planned"] += 1
                plans["changed"] += '"changed":true' in l
                plans["waited"] += '"play":null' in l
        if i == 0 and args.samples:
            me = f'"player":"Ai(1)-{args.deck.stem}"'
            print("== RAW SAMPLE BEGIN")
            for prefix in ("Flow: ", "AiDecision: ", "AiPlan: "):
                shown = 0
                for l in lines:
                    if l.startswith(prefix) and me in l and shown < args.samples:
                        print(l)
                        shown += 1
            for l in res.stderr.splitlines():
                if "is used by" in l:
                    print("STDERR:", l)
            print("== RAW SAMPLE END")

    decklist = flow_report.read_decklist(args.deck)
    report = flow_report.build_report(
        logs, deck=args.deck.stem.split("] ", 1)[-1].rsplit(" [", 1)[0], decklist=decklist,
        ai_hints=flow_report.read_ai_hints(decklist["commanders"] + decklist["main"],
                                           runner.forge_dir / "res"))
    if report.get("error"):
        print("no flow report:", report["error"])
        return 1
    print("== FLOW REPORT BEGIN")
    print(flow_report.render_text(report, max_cards=args.max_cards))
    print("== FLOW REPORT END")
    by_turn = {str(b["own_turn"]): b for b in report["by_turn"]}
    TURNS = ("3", "4", "5", "6", "7", "8", "9", "10")
    summary = {
        "label": args.label, "deck": args.deck.stem, "ai": ai,
        "games": report["games"], "complete": report["complete_games"],
        "wins": report["results"]["wins"],
        "losses": report["results"]["losses"],
        # Games Forge stopped at its clock (300 s): neither a win nor a loss.
        "cut_off": report["results"]["cut_off"],
        "avg_own_turns": report["results"]["avg_own_turns"],
        "commander_games_cast": report["commander"]["games_cast"],
        "commander_avg_first_cast": report["commander"]["avg_first_cast_turn"],
        # The average hides the games where it was never cast; the list does not.
        "commander_first_cast_turns": sorted(report["commander"]["first_cast_turns"]),
        "dead_turns": report["dead_turns"]["count"], "own_turns": report["own_turns"],
        "mana_unused": {t: by_turn[t]["avg_mana_unused"] for t in TURNS if t in by_turn},
        "spells": {t: by_turn[t]["avg_spells_cast"] for t in TURNS if t in by_turn},
        # Turns behind each of those averages, so arms can be pooled by weight.
        "turn_games": {t: by_turn[t]["games"] for t in TURNS if t in by_turn},
        "cards": {c["name"]: [c["games_seen"], c["games_cast"], c["turns_held_castable"],
                              c["turns_held"], c["activations"], c["avg_cast_turn"]]
                  for c in report["cards"] if not c["land"]},
        "activated_any_turn": dict(sorted(activated.items())),
        "plans": plans,
        "ai_markers": sum(report["ai_markers"].values()),
    }
    print("ARM-SUMMARY " + json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
