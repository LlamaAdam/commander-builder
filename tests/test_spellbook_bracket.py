"""Commander Spellbook second opinion on brackets (2026-12-26).

Every reply used here is REAL: ``fixtures/spellbook_bracket_2026-12-26.json``
holds nine ``POST /estimate-bracket`` answers fetched by the CI capture
lane (see its ``_provenance``), and the ``.body`` file is one of them byte
for byte. Nothing in this file reaches the network: the module's urllib
opener is replaced by one that fails the test.
"""
from __future__ import annotations

import copy
import json
import urllib.error
from pathlib import Path

import pytest

from commander_builder import bracket_audit as ba
from commander_builder import spellbook_bracket as sb
from commander_builder import swap_process

FIXTURES = Path(__file__).parent / "fixtures"
CAPTURE = json.loads(
    (FIXTURES / "spellbook_bracket_2026-12-26.json").read_text(encoding="utf-8"))
DECKS = CAPTURE["decks"]
KEY = {
    "szarel": "59212fc24cd18337", "miku": "7c928bc70f8ab01e",
    "yuriko": "a01ea461eff56f88", "atraxa": "a13cd7aceb65b673",
    "rograkh": "f697fd5b706fc5c5", "hearthhull": "fcae28235249fd4a",
    "atogatog": "3aef8859d3ade851", "silverquill": "8a2630085a52ce88",
    "sisay": "991201aed65bec91",
}


@pytest.fixture(autouse=True)
def no_network(monkeypatch, tmp_path):
    def boom(*_a, **_k):
        raise AssertionError("a test tried to reach Commander Spellbook")
    monkeypatch.setattr(sb, "_urllib_opener", boom)
    monkeypatch.setattr(sb, "CACHE_DIR", tmp_path / "default-cache")


def _sent(which: str) -> list[str]:
    req = DECKS[KEY[which]]["request"]
    return [c["card"] for zone in ("commanders", "main") for c in req[zone]]


def _parsed(which: str) -> dict:
    return sb.parse_estimate(DECKS[KEY[which]]["response"], sent=_sent(which))


def _deck_text(which: str) -> str:
    req = DECKS[KEY[which]]["request"]
    return "\n".join(
        ["[metadata]", f"Name={which}", "[Commander]"]
        + [f"{c['quantity']} {c['card']}" for c in req["commanders"]]
        + ["[Main]"] + [f"{c['quantity']} {c['card']}" for c in req["main"]])


class Recorded:
    """An opener that answers from the capture, keyed by the posted deck."""

    def __init__(self, status: int = 200, headers: dict | None = None,
                 body: bytes | None = None):
        self.calls: list[dict] = []
        self.status, self.headers, self.body = status, headers or {}, body

    def __call__(self, url, body, headers):
        sent = json.loads(body)
        self.calls.append({"url": url, "headers": headers, "body": sent})
        if self.body is not None or self.status != 200:
            return self.status, self.headers, self.body or b""
        key = sb.deck_key(*[[(c["quantity"], c["card"]) for c in sent[z]]
                            for z in ("commanders", "main")])
        return 200, {}, json.dumps(DECKS[key]["response"]).encode("utf-8")


# ---- the capture itself ---------------------------------------------------- #
def test_capture_is_the_live_endpoint_unauthenticated():
    assert CAPTURE["_provenance"]["decks"] == len(DECKS) == 9
    for deck in DECKS.values():
        assert deck["status"] == 200
        assert deck["url"] == sb.ESTIMATE_URL
        assert deck["response_headers"]["Content-Type"] == "application/json"
        assert set(deck["response"]) == {"bracketTag", "cards", "combos"}


def test_request_body_matches_what_the_lane_posted():
    """The shipped request builder reproduces the captured request."""
    from commander_builder.dck_utils import read_deck_text
    text = read_deck_text(FIXTURES / "miku_sim_current_2026-12-20.dck", warn=False)
    commanders, main = sb.split_deck(text)
    assert sb.deck_key(commanders, main) == KEY["miku"]
    assert sb.deck_request(commanders, main) == DECKS[KEY["miku"]]["request"]
    label, commanders, main = sb._deck_from_ref(
        f"{FIXTURES / 'win_routes_corpus.json'}#Atraxa Infect")
    assert sb.deck_key(commanders, main) == KEY["atraxa"]


def test_deck_key_ignores_order_and_case():
    a = sb.deck_key([(1, "Atraxa")], [(1, "Sol Ring"), (2, "Island")])
    assert a == sb.deck_key([(1, "atraxa")], [(2, "ISLAND"), (1, "Sol Ring")])
    assert a != sb.deck_key([(1, "Atraxa")], [(1, "Sol Ring"), (3, "Island")])


# ---- parsing --------------------------------------------------------------- #
@pytest.mark.parametrize("which,tag,name,bracket", [
    ("silverquill", "E", "Exhibition", 1),
    ("miku", "P", "Powerful", 3),
    ("atraxa", "P", "Powerful", 3),
    ("szarel", "S", "Spicy", 3),
    ("yuriko", "R", "Ruthless", 4),
    ("hearthhull", "R", "Ruthless", 4),
    ("atogatog", "R", "Ruthless", 4),
    ("rograkh", "R", "Ruthless", 4),
    ("sisay", "B", "Banned", "banned"),
])
def test_tag_and_owner_mapped_bracket(which, tag, name, bracket):
    r = _parsed(which)
    assert (r["state"], r["tag"], r["tag_name"], r["bracket"]) == \
        ("checked", tag, name, bracket)
    assert r["tag_understood"] is True


@pytest.mark.parametrize("which", sorted(KEY))
def test_every_real_reply_is_fully_understood(which):
    r = _parsed(which)
    assert r["not_understood"] == []
    assert r["not_recognised"] == []


def test_the_map_is_the_owners_file_not_a_copy(tmp_path, monkeypatch):
    spec = swap_process.DEFAULT_SPEC_PATH.read_text(encoding="utf-8")
    line = "tag_to_bracket: {R: 4, S: 3, P: 3, O: 2, C: 2, E: 1, B: banned}"
    assert line in spec
    edited = tmp_path / "swap_process.yaml"
    edited.write_text(spec.replace(line, line.replace("S: 3", "S: 4")),
                      encoding="utf-8")
    monkeypatch.setenv(swap_process.OVERRIDE_ENV_VAR, str(edited))
    assert _parsed("szarel")["bracket"] == 4
    monkeypatch.delenv(swap_process.OVERRIDE_ENV_VAR)
    assert _parsed("szarel")["bracket"] == 3


def test_unreadable_owner_file_is_reported_not_raised(tmp_path, monkeypatch):
    monkeypatch.setenv(swap_process.OVERRIDE_ENV_VAR, str(tmp_path / "missing.yaml"))
    r = _parsed("yuriko")
    assert r["state"] == "checked" and r["tag"] == "R"
    assert r["bracket"] is None and r["tag_understood"] is False
    assert any("swap_process.yaml could not be read" in u for u in r["not_understood"])


def test_card_flags():
    assert _parsed("yuriko")["cards"]["extra_turn"] == [
        "Karn's Temporal Sundering", "Temporal Trespass"]
    assert _parsed("sisay")["cards"]["banned"] == ["Mana Crypt", "Flash"]
    mld = _parsed("atogatog")["cards"]["mass_land_denial"]
    assert len(mld) == 12 and {"Contamination", "Mana Vortex"} <= set(mld)
    assert _parsed("miku")["cards"]["game_changer"] == [
        "Aura Shards", "Gaea's Cradle", "Seedborn Muse"]
    assert len(_parsed("rograkh")["cards"]["game_changer"]) == 24


def test_combo_flags_and_fields():
    r = _parsed("hearthhull")
    assert len(r["combos"]) == 28
    locks = r["combo_flags"]["lock"]
    assert len(locks) == 9
    assert ["Glacial Chasm", "Icetill Explorer"] in [c["cards"] for c in locks]
    assert all(r["combo_flags"][k] == [] for k in (
        "skip_turns", "control_all_opponents", "control_some_opponents",
        "mass_land_denial", "extra_turn"))
    nissa = next(c for c in r["combos"]
                 if c["cards"] == ["Springheart Nantuko", "Nissa, Who Shakes the World"])
    assert (nissa["two_card"], nissa["tag"], nissa["bracket"], nissa["speed"]) == \
        ("definitely", "R", 4, 4)
    needs = [c for c in r["combos"] if c["requires"]]
    assert len(needs) == 3 and needs[0]["requires"] == ["Card that Earthbends"]
    gitrog = _parsed("szarel")["combos"][0]
    assert gitrog["cards"] == ["The Gitrog Monster", "Dakmor Salvage"]
    assert gitrog["two_card"] == "arguably" and gitrog["relevant"] is True
    assert "Infinite self-mill" in gitrog["produces"]


def test_raw_bytes_parse_like_the_trimmed_fixture():
    raw = (FIXTURES / "spellbook_bracket_miku_current_2026-12-26.body").read_bytes()
    assert len(raw) == DECKS[KEY["miku"]]["raw_bytes"]
    assert sb.parse_estimate(json.loads(raw), sent=_sent("miku")) == _parsed("miku")


def test_unknown_tag_and_fields_surface_as_not_understood():
    reply = copy.deepcopy(DECKS[KEY["hearthhull"]]["response"])
    reply["bracketTag"] = "Z"
    reply["verdictNote"] = "new"
    reply["cards"][0]["stax"] = True
    reply["cards"][1]["extraTurn"] = "maybe"
    reply["combos"][0]["winsOnTheSpot"] = True
    reply["combos"][1]["combo"]["bracketTag"] = "Q"
    r = sb.parse_estimate(reply, sent=_sent("hearthhull"))
    assert r["state"] == "checked"
    assert (r["tag"], r["bracket"], r["tag_understood"], r["tag_name"]) == \
        ("Z", None, False, "")
    text = "\n".join(r["not_understood"])
    for needle in ("tag `Z`", "`verdictNote`", "`stax` on 1 card",
                   "`extraTurn='maybe'`", "`winsOnTheSpot` on 1 combo",
                   "`combo tag Q`"):
        assert needle in text, needle


def test_a_known_tag_missing_from_the_map_is_not_understood():
    r = sb.parse_estimate(DECKS[KEY["yuriko"]]["response"], mapping={"S": 3})
    assert r["bracket"] is None and r["tag_understood"] is False
    assert "tag `R` (Ruthless) is not in swap_process.yaml" in r["not_understood"][0]


@pytest.mark.parametrize("payload", [
    [], "R", None, {}, {"bracketTag": "R"}, {"bracketTag": 4, "cards": [], "combos": []},
    {"detail": "Authentication credentials were not provided."},
])
def test_wrong_shape_is_not_understood_never_a_guess(payload):
    r = sb.parse_estimate(payload)
    assert r["state"] == "not_understood" and r["reason"]
    assert "tag" not in r


def test_a_card_missing_from_the_reply_is_reported():
    reply = copy.deepcopy(DECKS[KEY["yuriko"]]["response"])
    dropped = reply["cards"].pop(0)["card"]["name"]
    r = sb.parse_estimate(reply, sent=_sent("yuriko"))
    assert r["not_recognised"] == [dropped]


# ---- one deck: network, refusals, cache ------------------------------------ #
def test_estimate_deck_posts_once_then_serves_the_cache(tmp_path):
    opener = Recorded()
    first = sb.estimate_deck(_deck_text("yuriko"), opener=opener, cache_dir=tmp_path)
    assert first["state"] == "checked" and first["from_cache"] is False
    call = opener.calls[0]
    assert call["url"] == "https://backend.commanderspellbook.com/estimate-bracket"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["headers"]["User-Agent"].startswith("commander-builder/")
    assert "Authorization" not in call["headers"]
    assert call["body"] == DECKS[KEY["yuriko"]]["request"]
    again = sb.estimate_deck(_deck_text("yuriko"), opener=opener, cache_dir=tmp_path)
    assert len(opener.calls) == 1
    assert again["from_cache"] is True and again["tag"] == "R"
    assert again["deck_key"] == KEY["yuriko"]
    assert (tmp_path / f"{KEY['yuriko']}.json").exists()


def test_cache_expires_and_can_be_bypassed(tmp_path):
    opener = Recorded()
    clock = [1_000_000.0]
    kw = dict(opener=opener, cache_dir=tmp_path, now=lambda: clock[0])
    sb.estimate_deck(_deck_text("miku"), **kw)
    clock[0] += 6 * 86400
    assert sb.estimate_deck(_deck_text("miku"), **kw)["from_cache"] is True
    assert sb.estimate_deck(_deck_text("miku"), use_cache=False, **kw)["from_cache"] is False
    clock[0] += 8 * 86400
    assert sb.estimate_deck(_deck_text("miku"), **kw)["from_cache"] is False
    assert len(opener.calls) == 3


def test_changed_deck_is_a_different_cache_entry(tmp_path):
    opener = Recorded(body=json.dumps(DECKS[KEY["miku"]]["response"]).encode())
    sb.estimate_deck(_deck_text("miku"), opener=opener, cache_dir=tmp_path)
    sb.estimate_deck(_deck_text("miku") + "\n1 Sol Ring", opener=opener, cache_dir=tmp_path)
    assert len(opener.calls) == 2


def test_offline_is_not_checked_not_an_exception(tmp_path):
    def down(*_a):
        raise urllib.error.URLError("Temporary failure in name resolution")
    r = sb.estimate_deck(_deck_text("miku"), opener=down, cache_dir=tmp_path)
    assert r["state"] == "not_checked"
    assert "could not be reached" in r["reason"] and "name resolution" in r["reason"]
    assert not list(tmp_path.iterdir())


def test_rate_limit_is_a_clear_message(tmp_path):
    opener = Recorded(status=429, headers={"Retry-After": "30"}, body=b"slow down")
    r = sb.estimate_deck(_deck_text("miku"), opener=opener, cache_dir=tmp_path)
    assert r["state"] == "not_checked" and r["rate_limited"] is True
    assert "rate limiting (HTTP 429), retry after 30 s" in r["reason"]


@pytest.mark.parametrize("status,body,state,needle", [
    (401, b'{"detail":"no"}', "not_checked", "HTTP 401"),
    (503, b"", "not_checked", "HTTP 503"),
    (200, b"<html>maintenance</html>", "not_understood", "not JSON"),
    (200, b'{"detail": "moved"}', "not_understood", "lacks bracketTag"),
])
def test_refusals_and_odd_bodies(tmp_path, status, body, state, needle):
    opener = Recorded(status=status, body=body)
    r = sb.estimate_deck(_deck_text("miku"), opener=opener, cache_dir=tmp_path)
    assert r["state"] == state and needle in r["reason"]
    assert not list(tmp_path.iterdir()), "only a good reply is cached"


def test_empty_deck_sends_nothing(tmp_path):
    opener = Recorded()
    assert sb.estimate_deck("", opener=opener, cache_dir=tmp_path)["state"] == "not_checked"
    assert opener.calls == []


def test_post_estimate_returns_http_errors_and_never_raises(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen.update(method=req.get_method(), url=req.full_url,
                    ctype=req.get_header("Content-type"), data=req.data)
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many", {"Retry-After": "5"}, None)

    monkeypatch.undo()  # the real opener, with urlopen itself replaced
    monkeypatch.setattr(sb.urllib.request, "urlopen", fake_urlopen)
    reply = sb.post_estimate({"commanders": [], "main": [{"card": "Sol Ring", "quantity": 1}]})
    assert reply["status"] == 429 and reply["error"] is None
    assert seen["method"] == "POST" and seen["ctype"] == "application/json"
    assert json.loads(seen["data"])["main"][0]["card"] == "Sol Ring"

    def dead(req, timeout=None):
        raise TimeoutError("timed out")
    monkeypatch.setattr(sb.urllib.request, "urlopen", dead)
    reply = sb.post_estimate({"commanders": [], "main": []})
    assert reply["status"] is None and "TimeoutError" in reply["error"]


# ---- politeness across a run ----------------------------------------------- #
def test_second_opinion_pauses_between_requests_only(tmp_path):
    naps: list[float] = []
    opener = Recorded()
    asker = sb.SecondOpinion(opener=opener, cache_dir=tmp_path, sleep=naps.append)
    for which in ("miku", "yuriko", "miku", "atraxa"):
        assert asker.ask(_deck_text(which))["state"] == "checked"
    assert asker.requests_sent == 3 and len(opener.calls) == 3
    assert naps == [sb.REQUEST_SLEEP_SEC, sb.REQUEST_SLEEP_SEC]


# NO REAL 429 REPLY EXISTS AS A FIXTURE. The owner's run got HTTP 429 from
# Commander Spellbook after about 190 requests, but nothing of that reply
# was saved, and the capture lane has never been rate limited. So the
# tests below invent no response body: the module's own transport seam
# (the ``opener`` callable) returns status 429 with an EMPTY body, and with
# or without a ``Retry-After`` header (a standard HTTP header, RFC 9110;
# whether Spellbook sends one is not known). Only the control flow is
# tested: wait, same deck again, give up after a few in a row.
class RateLimitedThen:
    """An opener that answers 429 ``n`` times, then from the capture."""

    def __init__(self, n: int, headers: dict | None = None):
        self.n, self.headers, self.good = n, headers or {}, Recorded()
        self.decks: list[str] = []

    def __call__(self, url, body, headers):
        sent = json.loads(body)
        self.decks.append(sent["commanders"][0]["card"] if sent["commanders"] else "?")
        if self.n > 0:
            self.n -= 1
            return 429, self.headers, b""
        return self.good(url, body, headers)


def test_a_rate_limit_is_waited_out_and_the_same_deck_asked_again(tmp_path, capsys):
    naps: list[float] = []
    opener = RateLimitedThen(1)
    asker = sb.SecondOpinion(opener=opener, cache_dir=tmp_path, sleep=naps.append)
    first = asker.ask(_deck_text("miku"))
    second = asker.ask(_deck_text("yuriko"))
    assert first["state"] == "checked" and second["state"] == "checked"
    # Same deck twice (the 429, then the retry), then the next deck.
    assert opener.decks[0] == opener.decks[1] != opener.decks[2]
    # 60 s for the 429 (no Retry-After), then the ordinary pauses.
    assert naps == [sb.RATE_LIMIT_WAIT_SEC, sb.REQUEST_SLEEP_SEC, sb.REQUEST_SLEEP_SEC]
    assert (sb.RATE_LIMIT_WAIT_SEC, sb.REQUEST_SLEEP_SEC) == (60.0, 3.0)
    assert not asker.rate_limited and asker.rate_limit_waits == 1
    err = capsys.readouterr().err.splitlines()
    assert err == ["Spellbook: rate limited (HTTP 429) after 1 request(s); waiting 60 s, "
                   "then asking about the same deck again"]


def test_retry_after_header_sets_the_wait(tmp_path, capsys):
    naps: list[float] = []
    opener = RateLimitedThen(1, headers={"Retry-After": "17"})
    asker = sb.SecondOpinion(opener=opener, cache_dir=tmp_path, sleep=naps.append)
    assert asker.ask(_deck_text("miku"))["state"] == "checked"
    assert naps[0] == 17.0
    assert "waiting 17 s" in capsys.readouterr().err
    # The header's two legal forms, and junk.
    assert sb.retry_after_seconds("120", 0.0) == 120.0
    assert sb.retry_after_seconds("Sat, 26 Dec 2026 12:00:30 GMT", 1798286400.0) == 30.0
    assert sb.retry_after_seconds("soon", 0.0) is None and sb.retry_after_seconds(None, 0.0) is None


def test_second_opinion_gives_up_after_three_rate_limits_in_a_row(tmp_path, capsys):
    opener = Recorded(status=429)
    naps: list[float] = []
    asker = sb.SecondOpinion(opener=opener, cache_dir=tmp_path, sleep=naps.append)
    first = asker.ask(_deck_text("miku"))
    second = asker.ask(_deck_text("yuriko"))
    assert first["rate_limited"] and second["rate_limited"]
    assert "skipped" in second["reason"]
    assert len(opener.calls) == sb.RATE_LIMIT_GIVE_UP_AFTER == 3
    assert naps.count(sb.RATE_LIMIT_WAIT_SEC) == 2
    assert "3 times in a row; giving up" in capsys.readouterr().err


def test_a_good_reply_between_rate_limits_resets_the_count(tmp_path):
    class Alternating(RateLimitedThen):
        def __call__(self, url, body, headers):
            self.n = 1 if len(self.decks) % 2 == 0 else 0  # 429, good, 429, good ...
            return super().__call__(url, body, headers)
    opener = Alternating(0)
    asker = sb.SecondOpinion(opener=opener, cache_dir=tmp_path, sleep=lambda s: None)
    for which in ("miku", "yuriko", "atraxa", "rograkh"):
        assert asker.ask(_deck_text(which))["state"] == "checked", which
    assert asker.rate_limit_waits == 4 and not asker.rate_limited


def test_cache_hits_stay_free_and_progress_is_printed(tmp_path, capsys):
    naps: list[float] = []
    opener = Recorded()
    asker = sb.SecondOpinion(opener=opener, cache_dir=tmp_path, sleep=naps.append,
                             progress_every=2, total=5)
    for which in ("miku", "yuriko", "miku", "miku", "yuriko"):
        asker.ask(_deck_text(which))
    assert len(opener.calls) == 2 and naps == [sb.REQUEST_SLEEP_SEC]
    assert capsys.readouterr().err.splitlines() == [
        "Spellbook: 2 of 5 decks done (2 request(s) sent, 0 from the cache)",
        "Spellbook: 4 of 5 decks done (2 request(s) sent, 2 from the cache)"]
    assert sb.PROGRESS_EVERY == 25


def test_second_opinion_stops_after_a_dead_connection_but_serves_the_cache(tmp_path):
    sb.estimate_deck(_deck_text("atraxa"), opener=Recorded(), cache_dir=tmp_path)
    tries = []

    def down(*_a):
        tries.append(1)
        raise OSError("network is unreachable")
    asker = sb.SecondOpinion(opener=down, cache_dir=tmp_path, sleep=lambda s: None)
    first = asker.ask(_deck_text("miku"))
    second = asker.ask(_deck_text("yuriko"))
    cached = asker.ask(_deck_text("atraxa"))
    assert "could not be reached (OSError" in first["reason"]
    assert second["reason"].startswith("skipped: Commander Spellbook could not be reached")
    assert second["rate_limited"] is False
    assert cached["state"] == "checked" and cached["from_cache"] is True
    assert len(tries) == 1


# ---- comparison ------------------------------------------------------------ #
def _compare(which, declared, floor, estimate, **kw):
    return sb.compare(_parsed(which), deck_text=_deck_text(which),
                      declared=declared, floor=floor, estimate=estimate, **kw)


def test_compare_higher_lower_same():
    up = _compare("yuriko", 3, 4, 4)
    assert (up["agrees"], up["vs_tag"], up["vs_floor"]) == (False, "higher", "same")
    assert "DISAGREES (Spellbook is higher than the tag)" in up["lines"][0]
    down = _compare("silverquill", 2, 1, 2)
    assert (down["agrees"], down["vs_tag"], down["vs_estimate"]) == (False, "lower", "lower")
    same = _compare("atraxa", 3, 3, 3)
    assert same["agrees"] is True and "agrees with the tag" in same["lines"][0]
    assert "R (Ruthless) = B4 by the swap_process.yaml map" in up["lines"][0]


def test_spellbooks_top_tag_does_not_contradict_bracket_5():
    r = _compare("rograkh", 5, 5, 5)
    assert r["bracket"] == 4 and r["agrees"] is True
    assert (r["vs_tag"], r["vs_floor"], r["vs_estimate"]) == ("same",) * 3


def test_banned_tag_always_disagrees_and_names_the_cards():
    r = _compare("sisay", 4, 5, 5)
    assert r["bracket"] == "banned" and r["agrees"] is False
    assert r["only_spellbook"]["banned"] == ["Mana Crypt", "Flash"]
    assert any(line.startswith("Spellbook only: banned Mana Crypt, Flash")
               for line in r["lines"])


def test_untagged_deck_is_compared_with_the_estimate():
    r = _compare("atogatog", None, 3, 3)
    assert r["vs_tag"] == "n/a" and r["agrees"] is False
    assert "no [B<n>] tag" in r["lines"][0]
    assert "higher than the tool's estimate" in r["lines"][0]
    none = _compare("atogatog", None, None, None)
    assert none["agrees"] is None and "not compared" in none["lines"][0]


def test_what_spellbook_flagged_and_the_tool_did_not():
    r = _compare("hearthhull", 4, 4, 5, signals={"game_changers": []},
                 tool_combos=[{"cards": ["Glacial Chasm", "Icetill Explorer"],
                               "outcome_alone": "locks"}])
    only = r["only_spellbook"]
    assert len(only["lock_combos"]) == 8  # nine locks, one the tool also lists
    assert "Glacial Chasm + Icetill Explorer" not in only["lock_combos"]
    assert only["game_changer"] == ["Glacial Chasm", "Ancient Tomb", "Entomb", "Crop Rotation"]
    assert any("(definitely two-card)" in c for c in only["two_card_combos"])
    assert any(line.startswith("Spellbook only: lock combo ") for line in r["lines"])
    mld = _compare("atogatog", None, 3, 3, signals={"mld_cards": ["contamination"]})
    assert "Contamination" not in mld["only_spellbook"]["mass_land_denial"]
    assert len(mld["only_spellbook"]["mass_land_denial"]) == 11
    turns = _compare("yuriko", 3, 4, 4, signals={
        "extra_turn_cards": ["karn's temporal sundering", "temporal trespass"]})
    assert turns["only_spellbook"]["extra_turn"] == []


def test_what_the_tool_flagged_and_spellbook_did_not():
    r = _compare(
        "miku", 3, 4, 4,
        signals={"game_changers": ["gaea's cradle", "akroma's will"],
                 "mld_cards": ["break down"], "extra_turn_cards": []},
        tool_combos=[{"cards": ["Aetherflux Reservoir", "Bloombrute"],
                      "outcome_alone": "wins"}])
    assert r["only_tool"]["game_changer"] == ["Akroma's Will"]
    assert r["only_tool"]["mass_land_denial"] == ["Break Down"]
    assert r["only_tool"]["combos"] == ["Aetherflux Reservoir + Bloombrute (wins)"]
    assert r["only_spellbook"]["game_changer"] == ["Aura Shards", "Seedborn Muse"]
    assert "tool only: combo Aetherflux Reservoir + Bloombrute (wins)" in r["lines"]


def test_long_lists_are_shortened_in_text_but_whole_in_data():
    r = _compare("atogatog", None, 3, 3)
    line = next(x for x in r["lines"] if x.startswith("Spellbook only: mass land denial"))
    assert line.endswith("and 6 more (--json lists all)")
    assert len(r["only_spellbook"]["mass_land_denial"]) == 12


def test_not_checked_and_not_understood_have_their_own_line():
    r = sb.compare({"state": "not_checked", "reason": "Commander Spellbook could "
                    "not be reached (URLError)"}, deck_text="", declared=3,
                   floor=3, estimate=3)
    assert r["agrees"] is None
    assert r["lines"] == ["Spellbook: not checked (Commander Spellbook could not "
                          "be reached (URLError))"]
    odd = sb.compare(sb.parse_estimate({"detail": "x"}), deck_text="",
                     declared=3, floor=3, estimate=3)
    assert odd["lines"][0].startswith("Spellbook: not understood (")


def test_every_printed_line_follows_the_owners_style_rule():
    for which in KEY:
        for line in _compare(which, 3, 3, 3)["lines"]:
            assert swap_process.breaks_style(line) == [], line
    curly = sb.compare({"state": "not_checked", "reason": "odd \u2014 \u201cquote\u201d"},
                       deck_text="", declared=None, floor=None, estimate=None)
    assert swap_process.breaks_style(curly["lines"][0]) == []


def test_lag_label_uses_the_owners_wording():
    assert sb.lag_label("unofficial_may_lag_rules", "2026-12-14") == \
        "unofficial; may lag the rules of 2026-12-14"
    assert sb.lag_label("", "2026-12-14") == "unofficial (rules of 2026-12-14)"
    _map, status, problem = sb.tag_to_bracket()
    assert status == "unofficial_may_lag_rules" and problem == ""
    assert _map == {"R": 4, "S": 3, "P": 3, "O": 2, "C": 2, "E": 1, "B": "banned"}


# ---- the audit ------------------------------------------------------------- #
TAGS = {"yuriko": 3, "szarel": 2, "sisay": 4, "silverquill": 2, "atogatog": None}


@pytest.fixture
def deck_dir(tmp_path):
    folder = tmp_path / "decks"
    folder.mkdir()
    for which, tag in TAGS.items():
        name = which + (f" [B{tag}]" if tag else "")
        (folder / f"{name}.dck").write_text(_deck_text(which), encoding="utf-8")
    return folder


def _asker(tmp_path, opener=None):
    return sb.SecondOpinion(opener=opener or Recorded(), cache_dir=tmp_path / "cache",
                            sleep=lambda s: None)


def test_audit_without_the_flag_is_offline_and_unchanged(deck_dir):
    report = ba.audit_dir([deck_dir])  # the autouse opener fails on any request
    assert report["spellbook"] is None
    assert all(f["spellbook"] is None for f in report["findings"])
    assert "Spellbook" not in ba.format_text(report)


def test_second_opinion_changes_no_verdict(deck_dir, tmp_path):
    plain_run = ba.audit_dir([deck_dir])
    opener = Recorded()
    with_it = ba.audit_dir([deck_dir], spellbook=_asker(tmp_path, opener))
    assert len(opener.calls) == len(TAGS)

    def core(report):
        return [{k: v for k, v in f.items() if k != "spellbook"}
                for f in report["findings"]]
    assert core(with_it) == core(plain_run)
    for key in ("contradicted", "estimate_differs_only", "insufficient_signal"):
        assert with_it[key] == plain_run[key] or \
            [f["deck"] for f in with_it[key]] == [f["deck"] for f in plain_run[key]]
    assert all("_signals" not in f for f in with_it["findings"])
    assert all(f["spellbook"]["state"] == "checked" for f in with_it["findings"])


def test_audit_reports_agreement_per_deck(deck_dir, tmp_path):
    report = ba.audit_dir([deck_dir], spellbook=_asker(tmp_path))
    by = {f["deck"].split(" [")[0].replace(".dck", ""): f for f in report["findings"]}
    yuriko = by["yuriko"]
    # The tool already floors this deck at 4 (two extra-turn cards); Spellbook
    # says the same bracket and both differ from the [B3] tag.
    assert yuriko["floor"] == 4 and yuriko["spellbook"]["bracket"] == 4
    assert (yuriko["spellbook"]["vs_tag"], yuriko["spellbook"]["vs_floor"]) == \
        ("higher", "same")
    assert yuriko["spellbook"]["only_spellbook"]["extra_turn"] == []
    assert by["sisay"]["spellbook"]["bracket"] == "banned"
    assert by["silverquill"]["spellbook"]["vs_tag"] == "lower"
    szarel = by["szarel"]["spellbook"]
    assert szarel["tag"] == "S" and szarel["only_spellbook"]["two_card_combos"] == []
    assert szarel["only_tool"]["combos"] == []  # both list Gitrog + Dakmor
    summary = report["spellbook"]
    assert summary["checked"] == 5 and summary["from_cache"] == 0
    assert summary["agree"] + summary["disagree"] == 5
    assert summary["label"] == "unofficial; may lag the rules of 2026-12-14"


def test_audit_text_is_labelled_and_plain(deck_dir, tmp_path):
    text = ba.format_text(ba.audit_dir([deck_dir], spellbook=_asker(tmp_path)))
    section = text[text.index("  Spellbook second opinion"):]
    assert "Spellbook second opinion (unofficial; may lag the rules of 2026-12-14)" in section
    assert "it changes no floor, verdict or tag above" in section
    assert "Spellbook: 5 checked (0 from the local cache)" in section
    assert swap_process.breaks_style(section) == []


def test_second_run_is_served_from_the_cache(deck_dir, tmp_path):
    ba.audit_dir([deck_dir], spellbook=_asker(tmp_path))
    opener = Recorded()
    report = ba.audit_dir([deck_dir], spellbook=_asker(tmp_path, opener))
    assert opener.calls == [] and report["spellbook"]["from_cache"] == 5


def test_audit_survives_no_network_and_rate_limits(deck_dir, tmp_path):
    def down(*_a):
        raise OSError("network is unreachable")
    report = ba.audit_dir([deck_dir], spellbook=_asker(tmp_path, down))
    assert report["spellbook"]["not_checked"] == 5 and report["spellbook"]["checked"] == 0
    assert "Spellbook: not checked (Commander Spellbook could not be reached" in \
        ba.format_text(report)
    limited = Recorded(status=429)
    report = ba.audit_dir([deck_dir], spellbook=_asker(tmp_path, limited))
    assert len(limited.calls) == sb.RATE_LIMIT_GIVE_UP_AFTER, \
        "three 429s in a row stop the run's requests"
    assert report["spellbook"]["rate_limited"] is True
    assert "rate limited (HTTP 429)" in ba.format_text(report)


def test_audit_deck_argument(deck_dir, tmp_path):
    path = deck_dir / "yuriko [B3].dck"
    with ba.offline_game_changers():
        assert ba.audit_deck(path)["spellbook"] is None
        finding = ba.audit_deck(path, spellbook=_asker(tmp_path))
        missing = ba.audit_deck(deck_dir / "nope [B3].dck", spellbook=_asker(tmp_path))
    assert finding["spellbook"]["tag"] == "R"
    assert missing["state"] == "unreadable" and missing["spellbook"] is None


def test_cli_flag(deck_dir, tmp_path, monkeypatch, capsys):
    opener = Recorded()
    monkeypatch.setattr(sb, "_urllib_opener", opener)
    monkeypatch.setattr(sb, "REQUEST_SLEEP_SEC", 0)
    monkeypatch.setattr(sb.time, "sleep", lambda s: None)
    assert ba.main(["--deck-dir", str(deck_dir), "--spellbook"]) == 0
    out = capsys.readouterr().out
    assert "Spellbook second opinion (unofficial; may lag the rules of 2026-12-14)" in out
    assert len(opener.calls) == 5
    assert ba.main(["--deck-dir", str(deck_dir), "--spellbook", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert len(opener.calls) == 5 and report["spellbook"]["from_cache"] == 5
    assert ba.main(["--deck-dir", str(deck_dir), "--spellbook-refresh"]) == 0
    capsys.readouterr()
    assert len(opener.calls) == 10
    assert ba.main(["--deck-dir", str(deck_dir)]) == 0
    assert "Spellbook" not in capsys.readouterr().out and len(opener.calls) == 10


# ---- the capture lane form ------------------------------------------------- #
def test_capture_form_saves_bytes_and_a_sidecar(tmp_path):
    request = tmp_path / "request.txt"
    request.write_text(
        f"estimate-bracket: {FIXTURES / 'win_routes_corpus.json'}#Atraxa Infect\n"
        "url: https://example.invalid/\n", encoding="utf-8")
    opener = Recorded()
    assert sb.capture_requests(request, tmp_path / "out", opener=opener,
                               sleep=lambda s: None) == 1
    key = KEY["atraxa"]
    body = (tmp_path / "out" / f"spellbook_bracket_{key}.body").read_bytes()
    assert json.loads(body)["bracketTag"] == "P"
    meta = json.loads((tmp_path / "out" / f"spellbook_bracket_{key}.json").read_text("utf-8"))
    assert meta["deck_key"] == key and meta["request"]["auth"] == "none"
    assert meta["attempts"][0]["status"] == 200
    assert meta["request"]["body"] == DECKS[key]["request"]


def test_capture_form_records_a_refusal_and_tries_the_slash_once(tmp_path):
    request = tmp_path / "request.txt"
    request.write_text(
        f"estimate-bracket: {FIXTURES / 'miku_sim_current_2026-12-20.dck'}\n",
        encoding="utf-8")
    opener = Recorded(status=404, body=b"Not Found")
    sb.capture_requests(request, tmp_path / "out", opener=opener, sleep=lambda s: None)
    assert [c["url"] for c in opener.calls] == [sb.ESTIMATE_URL, sb.ESTIMATE_URL + "/"]
    meta = json.loads(next((tmp_path / "out").glob("*.json")).read_text("utf-8"))
    assert [a["status"] for a in meta["attempts"]] == [404, 404]
    assert meta["attempts"][0]["body_head"] == "Not Found"
    assert next((tmp_path / "out").glob("*.body")).read_bytes() == b"Not Found"
