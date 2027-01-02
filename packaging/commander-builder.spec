# PyInstaller spec — Commander Builder desktop app (FP-010).
#
# Build:  python scripts/build_desktop.py
#    or:  pyinstaller --noconfirm packaging/commander-builder.spec
#
# One-FOLDER build (COLLECT) rather than one-file: pywebview's native
# backend (EdgeChromium via pythonnet on Windows) unpacks more reliably
# from a folder than a self-extracting one-file stub. Output lands in
# dist/CommanderBuilder/CommanderBuilder.exe.
#
# Heavy runtime data (Forge JAR, JRE, mtg_cards/) is intentionally NOT
# bundled — see docs/fp010-plan.md. Only the Python app + Flask
# templates/static ship in the EXE.
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(os.getcwd())
PKG = ROOT / "src" / "commander_builder"

# Flask resolves templates/ + static/ relative to the package dir. Bundle
# them under the same package-relative path so create_app() finds them
# inside PyInstaller's _MEIPASS extraction dir.
#
# The whole package data/ dir ships (2026-07 refresh): it now carries
# oracle_diff_buckets.json (FP-009 oracle-text presentation, read via
# Path(__file__).parent / "data" in oracle_diff.py) in addition to the
# optional app icon — bundling the dir keeps future package-data files
# from silently missing in the EXE. (2026-12-19: user_rules.yaml, the
# deck owner's rules, rides in the same way. 2027-01-01: so do the two
# committed combo files, combos_top1500.json and
# combos_two_card_supplement.json, which moved into the package dir
# because the EXE was loading the 20-entry fallback list without them.)
# Repo-root data/ (a locally refreshed combos.json,
# corpus_theme_norms.v1.json) is NOT bundled: those are gitignored
# derived artifacts and every reader has an explicit in-code fallback /
# flag-gate for their absence, same as a fresh dev checkout.
_ICON_SRC = PKG / "data" / "commander_builder_icon.png"
datas = [
    (str(PKG / "web" / "templates"), "commander_builder/web/templates"),
    (str(PKG / "web" / "static"), "commander_builder/web/static"),
    (str(PKG / "data"), "commander_builder/data"),
]

# Blueprints are imported dynamically by create_app, the route modules
# lazy-import heavyweight commander_builder deps inside handlers, and
# pywebview's platform backend is imported lazily — collect the WHOLE
# first-party package (pure Python, tiny) plus webview so the freezer
# keeps them all. (Pre-refresh this only collected commander_builder.web,
# which left the FP-007 card/rules/library blueprints' lazy deps to
# bytecode analysis alone.)
hiddenimports = (
    collect_submodules("commander_builder")
    + collect_submodules("webview")
    # yaml (2026-12-19): the first core dependency. user_rules.py imports
    # it inside a function, which the freezer's bytecode scan does find,
    # but a rules file that cannot be parsed in the EXE would silently
    # cost the advisor its rules block — so it is named here too.
    + ["flask", "jinja2", "yaml"]
)

block_cipher = None

a = Analysis(
    [str(ROOT / "packaging" / "desktop_entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest"],
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="CommanderBuilder",
    debug=False,
    strip=False,
    upx=False,
    console=False,  # GUI app -- suppress the console window
    # Use the .ico version for the Windows EXE taskbar / file icon if it
    # exists alongside the PNG. Falls back to None (no icon) gracefully.
    icon=str(_ICON_SRC.with_suffix(".ico")) if _ICON_SRC.with_suffix(".ico").exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="CommanderBuilder",
)
