"""FP-010 slice 1 — first-run dependency detection + Forge downloader.

A packaged EXE ships only the Python app; the heavy runtime data lives on
disk and may be absent on first launch:

  - **Forge** (`vendor/forge/forge-gui-desktop-*-jar-with-dependencies.jar`)
    — the sim engine. Auto-downloadable from the Card-Forge GitHub releases.
  - **JRE** (`vendor/jre/bin/java[.exe]`) — needed to run the Forge JAR.
    Platform-specific; reported but not auto-installed in this slice.
  - **mtg_cards/** — Scryfall oracle/image cache. Primes itself on demand
    via `scryfall_client`; reported but not bulk-downloaded here.

This module is import-safe with no heavy deps. ``check_dependencies()`` is
pure detection (fully testable); ``download_forge()`` streams the latest
release JAR (HTTP injectable for tests). Wired into the desktop launcher so
a first-run user gets a clear "what's missing + how to get it" message
instead of silent per-request Forge errors.
"""
from __future__ import annotations

import hashlib
import json
import logging
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

FORGE_RELEASES_API = "https://api.github.com/repos/Card-Forge/forge/releases/latest"
TEMURIN_RELEASES_API = (
    "https://api.github.com/repos/adoptium/temurin17-binaries/releases/latest"
)
_USER_AGENT = "commander-builder/0.2 (+https://github.com/LlamaAdam/commander-builder)"


@dataclass
class DependencyStatus:
    """Presence/absence of each external runtime dependency."""
    forge_jar: Optional[Path] = None      # the located fat jar, or None
    jre: Optional[Path] = None            # java[.exe], or None
    cards_dir: Optional[Path] = None      # mtg_cards dir if it exists, else None
    notes: list[str] = field(default_factory=list)

    @property
    def forge_present(self) -> bool:
        return self.forge_jar is not None

    @property
    def jre_present(self) -> bool:
        return self.jre is not None

    @property
    def cards_present(self) -> bool:
        return self.cards_dir is not None

    @property
    def all_present(self) -> bool:
        return self.forge_present and self.jre_present and self.cards_present

    @property
    def missing(self) -> list[str]:
        out = []
        if not self.forge_present:
            out.append("forge")
        if not self.jre_present:
            out.append("jre")
        if not self.cards_present:
            out.append("mtg_cards")
        return out

    def to_dict(self) -> dict:
        return {
            "forge_jar": str(self.forge_jar) if self.forge_jar else None,
            "jre": str(self.jre) if self.jre else None,
            "cards_dir": str(self.cards_dir) if self.cards_dir else None,
            "missing": self.missing,
            "all_present": self.all_present,
            "notes": list(self.notes),
        }


def _find_forge_jar(forge_dir: Path) -> Optional[Path]:
    """Highest-version fat jar in ``forge_dir`` (version-aware, mirrors the
    fix in forge_runner — not a lexicographic first-match)."""
    import re
    jars = [
        j for j in forge_dir.glob("forge-gui-desktop-*.jar")
        if "jar-with-dependencies" in j.name
    ]
    if not jars:
        return None

    def _ver(p: Path) -> tuple:
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", p.name)
        return tuple(int(g) for g in m.groups()) if m else (0, 0, 0)

    return max(jars, key=_ver)


def _find_jre(jre_dir: Path) -> Optional[Path]:
    for name in ("java.exe", "java"):
        cand = jre_dir / "bin" / name
        if cand.exists():
            return cand
    # System java is acceptable too (forge_runner falls back to PATH).
    import shutil
    sys_java = shutil.which("java")
    return Path(sys_java) if sys_java else None


def check_dependencies(
    forge_dir: Optional[Path] = None,
    jre_dir: Optional[Path] = None,
    cards_dir: Optional[Path] = None,
) -> DependencyStatus:
    """Detect Forge / JRE / mtg_cards. Defaults mirror the dev layout
    (``forge_runner.VENDOR_*`` + ``scryfall_client``'s cards dir)."""
    from .forge_runner import VENDOR_FORGE, VENDOR_JRE
    forge_dir = forge_dir or VENDOR_FORGE
    jre_dir = jre_dir or VENDOR_JRE
    if cards_dir is None:
        try:
            from .scryfall_client import _resolve_cards_dir
            cards_dir = _resolve_cards_dir()
        except Exception:  # noqa: BLE001
            cards_dir = None

    status = DependencyStatus(
        forge_jar=_find_forge_jar(forge_dir) if forge_dir.exists() else None,
        jre=_find_jre(jre_dir),
        cards_dir=cards_dir if (cards_dir and Path(cards_dir).exists()) else None,
    )
    if not status.forge_present:
        status.notes.append(
            "Forge jar missing - run `commander-builder-bootstrap "
            "--download-forge` or grab it from "
            "github.com/Card-Forge/forge/releases.")
    if not status.jre_present:
        status.notes.append(
            "Java not found - install a JRE 17+ (or drop one under "
            "vendor/jre/). Forge needs Java to run.")
    if not status.cards_present:
        status.notes.append(
            "mtg_cards cache absent - it primes itself from Scryfall on "
            "demand; audits/images will be slower until it warms.")
    return status


def _pick_forge_jar_asset(release: dict) -> Optional[dict]:
    """From a GitHub `releases/latest` payload, pick the desktop fat-jar
    asset. Returns the asset dict (has ``name`` + ``browser_download_url``)
    or None when the release has no matching asset."""
    assets = release.get("assets") or []
    candidates = [
        a for a in assets
        if isinstance(a, dict)
        and "forge-gui-desktop-" in (a.get("name") or "")
        and "jar-with-dependencies" in (a.get("name") or "")
        and (a.get("name") or "").endswith(".jar")
    ]
    if not candidates:
        return None
    # Prefer the newest by version in the filename (defensive — a release
    # normally ships one).
    import re

    def _ver(a: dict) -> tuple:
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", a.get("name", ""))
        return tuple(int(g) for g in m.groups()) if m else (0, 0, 0)

    return max(candidates, key=_ver)


# Forge's release assets, as actually published (captured 2026-09-28,
# tests/fixtures/forge_release_latest_2026-09-28.json): every release
# from 2.0.08 (2026-01-01) through 2.0.14 ships exactly
#   build.txt, forge-installer-<ver>.jar (IzPack), forge-installer-
#   <ver>.tar.bz2, version.txt (+ an iOS zip on 2.0.14)
# and NO standalone forge-gui-desktop-*-jar-with-dependencies.jar. The
# fat jar lives INSIDE the tar.bz2, at the top level next to res/
# (tests/fixtures/forge_bundle_2.0.14_listing.json) -- which is the
# layout forge_runner already launches from. So the picker prefers the
# legacy standalone jar if a release ever ships one again, and
# otherwise takes the bundle; download_forge extracts it in place. The
# weekly canary was red 5/5 on "no forge-gui-desktop fat jar found"
# because of this; it had never seen a release with that asset.
_FORGE_BUNDLE_SUFFIX = ".tar.bz2"


def _pick_forge_bundle_asset(release: dict) -> Optional[dict]:
    """The ``forge-installer-<ver>.tar.bz2`` bundle asset of a release,
    highest version if several, or None."""
    assets = release.get("assets") or []
    candidates = [
        a for a in assets
        if isinstance(a, dict)
        and (a.get("name") or "").startswith("forge-installer-")
        and (a.get("name") or "").endswith(_FORGE_BUNDLE_SUFFIX)
    ]
    if not candidates:
        return None
    import re

    def _ver(a: dict) -> tuple:
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", a.get("name", ""))
        return tuple(int(g) for g in m.groups()) if m else (0, 0, 0)

    return max(candidates, key=_ver)


def _pick_forge_asset(release: dict) -> tuple[Optional[dict], str]:
    """``(asset, kind)`` with kind ``"fat_jar"`` or ``"bundle"``;
    ``(None, "")`` when the release carries neither shape."""
    jar = _pick_forge_jar_asset(release)
    if jar is not None:
        return jar, "fat_jar"
    bundle = _pick_forge_bundle_asset(release)
    if bundle is not None:
        return bundle, "bundle"
    return None, ""


def _extract_forge_bundle(archive: Path, forge_dir: Path) -> Path:
    """Extract a ``forge-installer-<ver>.tar.bz2`` into ``forge_dir`` and
    return the fat jar it contained.

    The bundle is FLAT (no single top-level directory): the jar, the
    launcher scripts and ``res/`` sit at the archive root, so it extracts
    straight into ``forge_dir`` -- the same shape a user gets by
    unpacking the release by hand, and the one ``verify_forge`` and
    ``forge_runner`` already accept. Same zip-slip guards as
    ``extract_jre``. Raises RuntimeError when the archive yields no
    ``forge-gui-desktop-*-jar-with-dependencies.jar``.
    """
    import tarfile
    forge_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:bz2") as tf:
        try:
            tf.extractall(forge_dir, filter="data")
        except TypeError:  # Python < 3.12: no filter= arg.
            _ensure_tar_members_within(tf, forge_dir)
            tf.extractall(forge_dir)
    jar = _find_forge_jar(forge_dir)
    if jar is None:
        raise RuntimeError(
            f"{archive.name} extracted into {forge_dir} but contains no "
            "forge-gui-desktop-*-jar-with-dependencies.jar -- the bundle "
            "layout changed; re-probe the release through the capture lane"
        )
    return jar


# forge.profile.properties -- the file that makes a fresh Forge look in
# ./userdata for decks. Captured example (tests/fixtures/
# forge_profile_properties_example_2026-10-02.txt, from Card-Forge/forge
# forge-gui/forge.profile.properties.example): with the keys EMPTY, Forge
# uses platform defaults -- Linux ~/.forge/ for userDir, ~/.cache/forge/
# for cacheDir -- and the bundle ships only the .example. The runner's
# contract (forge_runner module docstring) is cwd == install dir with
# decks under <userDir>/decks/commander/, and every profile this repo
# manages sets userDir=./userdata. The canary learned this the hard way
# on 2026-10-02: after the bundle fix it ran a 4-game pod to completion
# with 0 wins on both sides, because the decks it seeded into
# vendor/forge/userdata were not where Forge was looking.
FORGE_PROFILE_FILENAME = "forge.profile.properties"
_FORGE_PROFILE_TEXT = (
    "# written by commander-builder (bootstrap.ensure_forge_profile)\n"
    "# Relative paths resolve against the Forge program directory.\n"
    "userDir=./userdata\n"
    "cacheDir=./userdata/cache\n"
    "cardPicsDir=\n"
    "cardPicsSubDirs=\n"
    "decksDir=\n"
    "decksConstructedDir=\n"
)


def ensure_forge_profile(forge_dir: Optional[Path] = None) -> Path:
    """Write ``forge.profile.properties`` into ``forge_dir`` if absent so
    Forge keeps decks, cache and forge.log under ``forge_dir/userdata``.

    Never overwrites an existing file -- an owner-tuned profile (custom
    pic dirs, a shared cache) must survive a re-download. Returns the
    profile path. The ``userdata/decks/commander`` directory is created
    too, so the first ``.dck`` copy has somewhere to land.
    """
    from .forge_runner import VENDOR_FORGE
    forge_dir = forge_dir or VENDOR_FORGE
    forge_dir.mkdir(parents=True, exist_ok=True)
    profile = forge_dir / FORGE_PROFILE_FILENAME
    if not profile.exists():
        profile.write_text(_FORGE_PROFILE_TEXT, encoding="utf-8")
    (forge_dir / "userdata" / "decks" / "commander").mkdir(parents=True, exist_ok=True)
    return profile


def _pick_jre_asset(release: dict, system: str, machine: str) -> Optional[dict]:
    """From an Adoptium/Temurin GitHub release payload, pick the JRE archive
    asset matching the caller's platform.

    Mirrors ``_pick_forge_jar_asset`` but keys off the OS + arch tokens that
    Temurin embeds in its asset names (e.g.
    ``OpenJDK17U-jre_x64_windows_hotspot_17.0.11_9.zip``):

      ``system``  is ``platform.system()``:
        "Windows" -> "windows", "Linux" -> "linux", "Darwin" -> "mac".
      ``machine`` is ``platform.machine()``:
        "AMD64"/"x86_64" -> "x64", "arm64"/"aarch64" -> "aarch64".

    Returns the matching asset dict (has ``name`` + ``browser_download_url``)
    or None when no asset matches.
    """
    os_token = {
        "windows": "windows",
        "linux": "linux",
        "darwin": "mac",
    }.get((system or "").lower())
    arch_token = {
        "amd64": "x64",
        "x86_64": "x64",
        "x64": "x64",
        "arm64": "aarch64",
        "aarch64": "aarch64",
    }.get((machine or "").lower())
    if os_token is None or arch_token is None:
        return None

    # The whole "_<arch>_<os>_" token, not the two words anywhere in the
    # name: "linux" is also inside "alpine-linux" (the musl build, which
    # does not run on a glibc system). And only the archive extract_jre
    # can unpack: the same release lists .msi / .pkg installers and
    # .json / .sig / .sha256.txt companions under the same prefix.
    platform_token = f"_{arch_token}_{os_token}_"
    extension = ".zip" if os_token == "windows" else ".tar.gz"
    assets = release.get("assets") or []
    for a in assets:
        if not isinstance(a, dict):
            continue
        name = (a.get("name") or "").lower()
        if not name:
            continue
        if "jre" not in name:
            continue
        if platform_token in name and name.endswith(extension):
            return a
    return None


def download_forge(
    forge_dir: Optional[Path] = None,
    *,
    _get_release: Optional[Callable[[], dict]] = None,
    _download: Optional[Callable[[str, Path], None]] = None,
) -> Path:
    """Download the latest Forge desktop fat-jar into ``forge_dir``.

    Releases since 2.0.08 ship the jar only inside the
    ``forge-installer-<ver>.tar.bz2`` bundle (see ``_pick_forge_asset``);
    that bundle is downloaded, checksum-verified, extracted flat into
    ``forge_dir`` and deleted. Returns the jar path either way. ``_get_release`` / ``_download`` are
    injectable for tests; defaults hit the GitHub API + stream the asset.
    Raises RuntimeError when no suitable asset is found.
    """
    from .forge_runner import VENDOR_FORGE
    forge_dir = forge_dir or VENDOR_FORGE
    get_release = _get_release or _fetch_latest_release
    download = _download or _stream_to_file

    release = get_release()
    asset, kind = _pick_forge_asset(release)
    if asset is None:
        raise RuntimeError(
            "no forge-gui-desktop fat jar and no forge-installer-<ver>.tar.bz2 "
            "bundle found in the latest GitHub release (assets: "
            + ", ".join(str(a.get("name")) for a in (release.get("assets") or [])
                        if isinstance(a, dict)) + ")")
    forge_dir.mkdir(parents=True, exist_ok=True)
    dest = forge_dir / asset["name"]
    download(asset["browser_download_url"], dest)
    _verify_asset_checksum(release, asset, dest, download)
    if kind == "fat_jar":
        return dest
    # Bundle: verified above (GitHub publishes a sha256 digest per asset),
    # extracted in place, archive removed so the ~300 MB is not kept twice
    # and check_dependencies' jar glob is the only thing left to find.
    try:
        jar = _extract_forge_bundle(dest, forge_dir)
    finally:
        dest.unlink(missing_ok=True)
    # A freshly extracted bundle has only forge.profile.properties.example;
    # without the real file Forge reads decks from ~/.forge (Linux), not
    # from the userdata/ this repo seeds. See ensure_forge_profile.
    ensure_forge_profile(forge_dir)
    return jar


def download_jre(
    jre_dir: Optional[Path] = None,
    *,
    system: Optional[str] = None,
    machine: Optional[str] = None,
    _get_release: Optional[Callable[[], dict]] = None,
    _download: Optional[Callable[[str, Path], None]] = None,
) -> Path:
    """Download a Temurin JRE 17 archive for the current platform into
    ``jre_dir`` and return the archive path.

    ``system`` / ``machine`` default to ``platform.system()`` /
    ``platform.machine()``. ``_get_release`` / ``_download`` are injectable
    for tests. Raises ``RuntimeError`` when no suitable asset is found.

    Note: this downloads only the *archive* (zip / tar.gz). Extraction is
    the caller's responsibility — a first-run UI can do it with
    ``zipfile`` or ``tarfile`` after the download completes.
    """
    import platform as _platform
    from .forge_runner import VENDOR_JRE
    jre_dir = jre_dir or VENDOR_JRE
    system = system or _platform.system()
    machine = machine or _platform.machine()

    get_release = _get_release or _fetch_temurin_release
    download = _download or _stream_to_file

    release = get_release()
    asset = _pick_jre_asset(release, system, machine)
    if asset is None:
        raise RuntimeError(
            f"no Temurin JRE asset found for system={system!r}, "
            f"machine={machine!r} in the latest release"
        )
    jre_dir.mkdir(parents=True, exist_ok=True)
    dest = jre_dir / asset["name"]
    download(asset["browser_download_url"], dest)
    _verify_asset_checksum(release, asset, dest, download)
    return dest


def _sha256_of(path: Path) -> str:
    """Hex SHA-256 of a file, streamed in chunks (the Forge jar is ~120 MB)."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 256), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expected_sha256(
    release: dict,
    asset: dict,
    download: Callable[[str, Path], None],
) -> Optional[str]:
    """Resolve the publisher's expected SHA-256 for a release asset.

    Prefers the GitHub API's per-asset ``digest`` field
    (``"sha256:<hex>"``); falls back to a ``<name>.sha256[.txt]``
    sidecar asset in the same release (Adoptium publishes these).
    Returns None when the release provides no checksum source.
    """
    digest = asset.get("digest") or ""
    if isinstance(digest, str) and digest.lower().startswith("sha256:"):
        return digest.split(":", 1)[1].strip().lower()

    sidecar_names = {
        f"{asset.get('name', '')}.sha256",
        f"{asset.get('name', '')}.sha256.txt",
    }
    for a in release.get("assets") or []:
        if isinstance(a, dict) and a.get("name") in sidecar_names:
            import tempfile
            with tempfile.TemporaryDirectory() as tmp:
                sidecar_path = Path(tmp) / a["name"]
                download(a["browser_download_url"], sidecar_path)
                text = sidecar_path.read_text(encoding="utf-8", errors="replace")
            # Sidecar format is "<hex>  <filename>" (sha256sum style).
            for token in text.split():
                if len(token) == 64 and all(c in "0123456789abcdefABCDEF" for c in token):
                    return token.lower()
    return None


def _verify_asset_checksum(
    release: dict,
    asset: dict,
    dest: Path,
    download: Callable[[str, Path], None],
) -> None:
    """Verify ``dest`` against the release's published SHA-256, if any.

    Raises RuntimeError (and removes the file) on mismatch — a corrupt or
    tampered download must not be left where ``check_dependencies`` would
    find and run it. When the release publishes no checksum we warn
    loudly rather than fail, so installs keep working for releases that
    omit digests.
    """
    expected = _expected_sha256(release, asset, download)
    if expected is None:
        # Library function — emit through logging, not stdout, so it
        # doesn't pollute the launcher subprocess's output stream.
        logger.warning(
            "no published SHA-256 for %r; skipping integrity verification.",
            asset.get("name"),
        )
        return
    actual = _sha256_of(dest)
    if actual != expected:
        dest.unlink(missing_ok=True)
        raise RuntimeError(
            f"checksum mismatch for {asset.get('name')!r}: "
            f"expected sha256 {expected}, got {actual}. "
            "Download removed - retry, and if it persists treat the "
            "release asset as suspect."
        )


def _ensure_zip_members_within(zf, dest: Path) -> None:
    """Zip-slip guard: refuse archive members that would escape ``dest``.

    Used for the zip path (and as the manual fallback for tar on
    Python < 3.12, where ``extractall(filter="data")`` isn't available).
    Validates member targets explicitly before extraction.
    """
    dest_resolved = dest.resolve()
    for member in zf.infolist():
        target = (dest / member.filename).resolve()
        if not target.is_relative_to(dest_resolved):
            raise RuntimeError(
                f"unsafe zip member path (zip-slip): {member.filename!r}"
            )


def _ensure_tar_members_within(tf, dest: Path) -> None:
    """Tar zip-slip guard for Python < 3.12, where ``extractall`` has no
    ``filter=`` argument.

    On 3.12+ the tar path uses ``filter="data"`` which blocks traversal,
    absolute paths, and unsafe links. This is the manual equivalent for
    older interpreters in the project's supported range (``>=3.10``):
    reject any member — including symlink/hardlink targets — that would
    resolve outside ``dest``.
    """
    dest_resolved = dest.resolve()
    for member in tf.getmembers():
        target = (dest / member.name).resolve()
        if not target.is_relative_to(dest_resolved):
            raise RuntimeError(
                f"unsafe tar member path (zip-slip): {member.name!r}"
            )
        # A link whose own name is safe can still point outside dest.
        if member.issym() or member.islnk():
            link_target = (target.parent / member.linkname).resolve()
            if not link_target.is_relative_to(dest_resolved):
                raise RuntimeError(
                    f"unsafe tar link target: {member.name!r} -> "
                    f"{member.linkname!r}"
                )


def extract_jre(archive: Path, jre_dir: Optional[Path] = None) -> Path:
    """Extract a downloaded Temurin JRE archive (.zip / .tar.gz) into
    ``jre_dir`` so that ``jre_dir/bin/java[.exe]`` exists.

    Temurin archives nest everything under a single top-level directory
    (e.g. ``jdk-17.0.11+9-jre/``); its contents are flattened into
    ``jre_dir``. Returns ``jre_dir``. Raises ``RuntimeError`` on an
    unsupported archive type or if extraction yields no ``bin/java``.
    """
    import shutil
    import tarfile
    import tempfile
    import zipfile
    from .forge_runner import VENDOR_JRE

    jre_dir = jre_dir or VENDOR_JRE
    name = archive.name.lower()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as zf:
                _ensure_zip_members_within(zf, tmp_path)
                zf.extractall(tmp_path)
        elif name.endswith((".tar.gz", ".tgz")):
            with tarfile.open(archive, "r:gz") as tf:
                # filter='data' (py3.12+) blocks path-traversal members.
                try:
                    tf.extractall(tmp_path, filter="data")
                except TypeError:  # Python < 3.12: no filter= arg.
                    _ensure_tar_members_within(tf, tmp_path)
                    tf.extractall(tmp_path)
        else:
            raise RuntimeError(f"unsupported JRE archive type: {archive.name}")

        # Flatten the single nested top-level dir, if present.
        entries = list(tmp_path.iterdir())
        src = entries[0] if (len(entries) == 1 and entries[0].is_dir()) else tmp_path
        # A macOS bundle keeps the runtime one level further down, under
        # Contents/Home. Only taken when there is no bin/ at this level.
        mac_home = src / "Contents" / "Home"
        if not (src / "bin").is_dir() and (mac_home / "bin").is_dir():
            src = mac_home

        jre_dir.mkdir(parents=True, exist_ok=True)
        for child in src.iterdir():
            target = jre_dir / child.name
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
            shutil.move(str(child), str(target))

    bindir = jre_dir / "bin"
    if not ((bindir / "java.exe").exists() or (bindir / "java").exists()):
        raise RuntimeError(
            f"JRE extraction did not produce bin/java under {jre_dir}"
        )
    return jre_dir


def ensure_jre(
    jre_dir: Optional[Path] = None,
    *,
    system: Optional[str] = None,
    machine: Optional[str] = None,
    _get_release: Optional[Callable[[], dict]] = None,
    _download: Optional[Callable[[str, Path], None]] = None,
) -> Path:
    """First-run convenience: download AND extract a Temurin JRE so
    ``jre_dir/bin/java[.exe]`` exists, unless it already does. Returns
    ``jre_dir``. Test seams mirror ``download_jre``."""
    from .forge_runner import VENDOR_JRE
    jre_dir = jre_dir or VENDOR_JRE
    bindir = jre_dir / "bin"
    if (bindir / "java.exe").exists() or (bindir / "java").exists():
        return jre_dir
    archive = download_jre(
        jre_dir, system=system, machine=machine,
        _get_release=_get_release, _download=_download,
    )
    return extract_jre(archive, jre_dir)


def prime_card_cache(
    names: Optional[list[str]] = None,
    *,
    _lookup: Optional[Callable[[str], Optional[dict]]] = None,
) -> dict:
    """Prime the Scryfall card-snapshot cache for a list of card names.

    ``names`` defaults to a small representative set (dual lands + 5 staples)
    chosen for quick first-run warm-up. Each card is fetched once via
    ``scryfall_client.lookup_card`` (cache-first, writes the snapshot on
    miss). Returns ``{"primed": [<name>, ...], "errors": [<name>, ...]}``.

    ``_lookup`` is injectable for tests; defaults to
    ``scryfall_client.lookup_card``.
    """
    _DEFAULT_PRIME_NAMES = [
        "Sol Ring", "Command Tower", "Arcane Signet",
        "Path to Exile", "Swords to Plowshares",
        "Cultivate", "Kodama's Reach",
        "Cyclonic Rift", "Demonic Tutor",
        "Rhystic Study",
    ]
    targets = names if names is not None else _DEFAULT_PRIME_NAMES

    if _lookup is None:
        from .scryfall_client import lookup_card as _lookup_fn
        _lookup = _lookup_fn

    primed: list[str] = []
    errors: list[str] = []
    for name in targets:
        try:
            result = _lookup(name)
            if result is not None:
                primed.append(name)
            else:
                errors.append(name)
        except Exception:  # noqa: BLE001
            errors.append(name)
    return {"primed": primed, "errors": errors}


def _fetch_temurin_release() -> dict:
    req = urllib.request.Request(
        TEMURIN_RELEASES_API,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def _fetch_latest_release() -> dict:
    req = urllib.request.Request(
        FORGE_RELEASES_API,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def _stream_to_file(url: str, dest: Path) -> None:
    """Stream ``url`` to ``dest`` (atomic via .part rename). The Forge jar
    is ~120 MB so we copy in chunks rather than read() it all into memory."""
    import shutil
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as fh:
        shutil.copyfileobj(resp, fh, length=1024 * 256)
    tmp.replace(dest)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="commander-builder-bootstrap",
        description="Check / fetch the desktop app's external dependencies "
                    "(Forge, JRE, mtg_cards).",
    )
    ap.add_argument("--check", action="store_true",
                    help="report dependency status and exit (default if no "
                         "other action given).")
    ap.add_argument("--download-forge", action="store_true",
                    help="download the latest Forge desktop jar.")
    ap.add_argument("--download-jre", action="store_true",
                    help="download a Temurin JRE 17 archive for the current "
                         "platform into vendor/jre/.")
    ap.add_argument("--prime-cards", action="store_true",
                    help="warm the Scryfall card-snapshot cache with a small "
                         "representative set of staple cards.")
    ap.add_argument("--prime-cards-list", nargs="+", metavar="NAME",
                    default=None,
                    help="prime the cache for specific card names (overrides "
                         "the built-in list; requires --prime-cards).")
    args = ap.parse_args(argv)

    rc = 0

    if args.download_forge:
        print("Downloading the latest Forge desktop jar...")
        try:
            jar = download_forge()
        except Exception as exc:  # noqa: BLE001
            print(f"  failed: {type(exc).__name__}: {exc}")
            rc = 1
        else:
            print(f"  saved: {jar}")

    if args.download_jre:
        print("Downloading Temurin JRE 17 archive...")
        try:
            arch = download_jre()
        except Exception as exc:  # noqa: BLE001
            print(f"  failed: {type(exc).__name__}: {exc}")
            rc = 1
        else:
            print(f"  saved: {arch}")
            print("  extracting...")
            try:
                jdir = extract_jre(arch)
            except Exception as exc:  # noqa: BLE001
                print(f"  extract failed: {type(exc).__name__}: {exc}")
                rc = 1
            else:
                print(f"  installed JRE -> {jdir}")

    if args.prime_cards:
        names = args.prime_cards_list  # None -> built-in default list
        print("Priming Scryfall card-snapshot cache...")
        result = prime_card_cache(names=names)
        print(f"  primed: {len(result['primed'])} cards")
        if result["errors"]:
            print(f"  errors: {result['errors']}")

    status = check_dependencies()
    print("Dependency status:")
    print(f"  Forge jar : {status.forge_jar or 'MISSING'}")
    print(f"  Java/JRE  : {status.jre or 'MISSING'}")
    print(f"  mtg_cards : {status.cards_dir or 'absent (primes on demand)'}")
    for note in status.notes:
        print(f"  - {note}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
