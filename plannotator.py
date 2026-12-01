from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

INPUT = "plannotator-packages"
VENDOR = "numtide/llm-agents.nix"
VENDOR_MANIFEST = "packages/plannotator/hashes.json"
WINDOWS_ASSET = "plannotator-win32-x64.exe"
MINIMUM_AGE = timedelta(days=3)
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
REVISION = r"[0-9a-f]{40}"
INSTALLER = "docs/operations/korolev-windows.md"
PINS = {
    "flake.nix": re.compile(rf'^ *{INPUT}\.url = "github:{re.escape(VENDOR)}/(?P<pin>{REVISION})";(?=\r?$)', re.M),
    INSTALLER: re.compile(
        rf"^pwsh [^\r\n]*https://plannotator\.ai/install\.ps1[^\r\n]* -Version v(?P<pin>{VERSION})(?= -VerifyAttestation\b)", re.M
    ),
    "README.md": re.compile(rf"^omp plugin install @plannotator/pi-extension@(?P<pin>{VERSION})(?=\r?$)", re.M),
}
RELEASES_URL = "https://api.github.com/repos/backnotprop/plannotator/releases?per_page=5"
EXTENSION_URL = "https://registry.npmjs.org/@plannotator%2fpi-extension"
HISTORY_URL = f"https://api.github.com/repos/{VENDOR}/commits?path={VENDOR_MANIFEST}&per_page=30"


def _get_json(url: str):
    request = Request(url, headers={"User-Agent": "glockyco-dependency-updater", "Accept": "application/json"})
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def _version(value: str) -> tuple[int, ...]:
    return tuple(map(int, value.split(".")))


def _aged(timestamp: str, cutoff: datetime) -> bool:
    return datetime.fromisoformat(timestamp) <= cutoff


def _recent_releases(current: str):
    releases = _get_json(RELEASES_URL)
    for next_page in range(2, 8):
        reached_current = False
        for release in releases:
            reached_current |= release["tag_name"] == f"v{current}"
            yield release
        if reached_current or len(releases) < 5 or next_page == 7:
            break
        releases = _get_json(f"{RELEASES_URL}&page={next_page}")


def _eligible_releases(current: str, cutoff: datetime) -> set[str]:
    candidates = set()
    for release in _recent_releases(current):
        tag = release["tag_name"]
        if release["draft"] or release["prerelease"] or not re.fullmatch(rf"v{VERSION}", tag):
            continue
        version = tag[1:]
        if _version(version) <= _version(current) or not _aged(release["published_at"], cutoff):
            continue
        if any(asset["name"] == WINDOWS_ASSET and asset["state"] == "uploaded" for asset in release["assets"]):
            candidates.add(version)
    if candidates:
        extension = _get_json(EXTENSION_URL)
        times = extension["time"]
        candidates = {
            version for version in candidates
            if version in extension["versions"] and version in times and _aged(times[version], cutoff)
        }
    return candidates


def _candidate(current: str, revision: str, now: datetime) -> tuple[str, str] | None:
    candidates = _eligible_releases(current, now - MINIMUM_AGE)
    if not candidates:
        return None
    newest = max(candidates, key=_version)
    best = None
    for commit in _get_json(HISTORY_URL):
        sha = commit["sha"]
        if not re.fullmatch(REVISION, sha):
            raise ValueError(f"Invalid Plannotator vendor revision: {sha!r}")
        if sha == revision:
            break
        version = _get_json(f"https://raw.githubusercontent.com/{VENDOR}/{sha}/{VENDOR_MANIFEST}")["version"]
        if version in candidates and (best is None or _version(version) > _version(best[0])):
            best = (version, sha)
            if version == newest:
                break
    return best


def validate_lock(checkout: Path, revision: str) -> None:
    lock = json.loads((checkout / "flake.lock").read_bytes())
    node = lock["nodes"][lock["nodes"][lock["root"]]["inputs"][INPUT]]
    selection = {"type": "github", "owner": "numtide", "repo": "llm-agents.nix", "rev": revision}
    if any(node[kind].get(key) != value for kind in ("original", "locked") for key, value in selection.items()):
        raise ValueError(f"flake.lock does not select the Plannotator vendor revision {revision}")


def prepare_update(checkout: Path, now: datetime | None = None) -> str | None:
    files = {}
    pins = {}
    for path, pattern in PINS.items():
        content = (checkout / path).read_bytes().decode("utf-8")
        matches = list(pattern.finditer(content))
        if len(matches) != 1:
            raise ValueError(f"Expected one Plannotator pin in {path}, got {len(matches)}")
        match = matches[0]
        files[path] = (content, *match.span("pin"))
        pins[path] = match["pin"]

    revision, installer, extension = pins["flake.nix"], pins[INSTALLER], pins["README.md"]
    if installer != extension:
        raise ValueError(f"Plannotator Windows installer {installer} and OMP extension {extension} differ")
    validate_lock(checkout, revision)
    candidate = _candidate(installer, revision, now or datetime.now(timezone.utc))
    if candidate is None:
        print(f"No eligible Plannotator update after {installer}")
        return None

    version, revision = candidate
    for path, (content, start, end) in files.items():
        pin = revision if path == "flake.nix" else version
        (checkout / path).write_bytes((content[:start] + pin + content[end:]).encode("utf-8"))
    print(f"Selected Plannotator {version} from vendor revision {revision}")
    return revision
