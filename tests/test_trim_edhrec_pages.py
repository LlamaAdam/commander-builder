"""scripts/trim_edhrec_pages.py: an empty capture never replaces a bundle."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "trim_edhrec_pages.py"


def _load():
    spec = importlib.util.spec_from_file_location("trim_edhrec_pages", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["trim_edhrec_pages"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_no_usable_pages_leaves_the_existing_bundle_alone(tmp_path, capsys):
    trim = _load()
    capture = tmp_path / "capture"
    capture.mkdir()
    # A capture-lane sidecar for a request that was refused: no body kept.
    (capture / "page_0.json").write_text(json.dumps({
        "url": trim.PREFIX + "commanders/krenko-mob-boss.json",
        "status": 403, "bytes": 0,
    }), encoding="utf-8")
    out = tmp_path / "bundle.json"
    out.write_text("previous bundle", encoding="utf-8")

    rc = trim.main([str(capture), "-o", str(out)])

    assert rc == 1
    assert out.read_text(encoding="utf-8") == "previous bundle"
    err = capsys.readouterr().err
    assert "not written" in err and err.isascii()
