"""Rewrite deck files so every card line carries the name Forge accepts.

The same command as ``commander-repair-forge-names`` (see
``commander_builder.repair_forge_names`` for what it does and why).
Dry run by default; ``--apply`` writes and keeps a ``.bak``.

    python scripts/repair_dck_forge_names.py
    python scripts/repair_dck_forge_names.py --apply
    python scripts/repair_dck_forge_names.py <deck dir> [--apply] [--recursive]
"""
from __future__ import annotations

from commander_builder.repair_forge_names import main

if __name__ == "__main__":
    raise SystemExit(main())
