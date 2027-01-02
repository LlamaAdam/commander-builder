"""Shipped data files (JSON / TOML / CSV / etc.).

This is a package only so ``[tool.setuptools.package-data]`` can
ship the JSON files alongside the Python modules. There's no
runtime code here — modules that need a data file load it via
``importlib.resources`` or a path computed off ``__file__``.

Currently:
  - ``oracle_diff_buckets.json`` — bucket rules for the oracle-text
    drift detector (#019 + #020). See ``commander_builder.oracle_diff
    .load_diff_buckets``.
  - ``user_rules.yaml`` — the deck owner's own deck-building rules
    (guards / signals / process), 2026-12-19. See
    ``commander_builder.user_rules.load_user_rules``.
  - ``swap_process.yaml`` - the deck owner's 12-step swap evaluation
    process (2026-12-25). See
    ``commander_builder.swap_process.load_swap_process``.
  - ``combos_top1500.json`` and ``combos_two_card_supplement.json`` -
    Commander Spellbook's combo data, redistributed with attribution
    (moved here from the repo-root ``data/`` folder on 2027-01-01 so an
    installed copy and the desktop EXE have them). See
    ``commander_builder.combo_detection.load_combos``.
"""
