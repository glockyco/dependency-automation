from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any

import plannotator

REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+$")
MODES = ("nix", "plannotator")
REQUIRED_KEYS = {"repository", "mode", "branch", "paths", "commands"}


class RegistryError(ValueError):
    """The managed-repository registry violates its contract."""


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RegistryError(f"Cannot read registry {path}: {error}") from error


def load_registry(path: Path) -> list[dict[str, Any]]:
    data = _load_json(path)
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise RegistryError("Registry schemaVersion must be 1")

    repositories = data.get("repositories")
    if not isinstance(repositories, list) or not repositories:
        raise RegistryError("Registry repositories must be a non-empty list")

    seen: set[tuple[str, str]] = set()
    branches: set[tuple[str, str]] = set()
    validated: list[dict[str, Any]] = []
    for entry in repositories:
        if not isinstance(entry, dict) or set(entry) != REQUIRED_KEYS:
            raise RegistryError(f"Repository entries must contain exactly {sorted(REQUIRED_KEYS)}")

        repository = entry["repository"]
        if not isinstance(repository, str) or not REPOSITORY.fullmatch(repository):
            raise RegistryError(f"Invalid repository name: {repository!r}")
        mode = entry["mode"]
        if mode not in MODES:
            raise RegistryError(f"Unknown update mode for {repository}: {mode!r}")
        if (repository, mode) in seen:
            raise RegistryError(f"Duplicate update mode for {repository}: {mode}")
        seen.add((repository, mode))

        branch = entry["branch"]
        if not isinstance(branch, str) or not branch.startswith("automation/"):
            raise RegistryError(f"Invalid automation branch for {repository}: {branch!r}")
        if (repository, branch) in branches:
            raise RegistryError(f"Duplicate update branch for {repository}: {branch}")
        branches.add((repository, branch))

        paths = entry["paths"]
        if not isinstance(paths, list) or not paths or len(paths) != len(set(paths)):
            raise RegistryError(f"Paths for {repository} must be a unique non-empty list")
        for raw_path in paths:
            if not isinstance(raw_path, str):
                raise RegistryError(f"Invalid managed path for {repository}: {raw_path!r}")
            managed_path = PurePosixPath(raw_path)
            if managed_path.is_absolute() or ".." in managed_path.parts or raw_path in {"", "."}:
                raise RegistryError(f"Invalid managed path for {repository}: {raw_path!r}")

        commands = entry["commands"]
        if not isinstance(commands, list) or not commands:
            raise RegistryError(f"Commands for {repository} must be a non-empty list")
        for command in commands:
            if (
                not isinstance(command, list)
                or not command
                or not all(isinstance(argument, str) and argument and "\0" not in argument for argument in command)
            ):
                raise RegistryError(f"Commands for {repository} must be non-empty argument arrays")
        if mode == "nix" and commands[0] != ["nix", "flake", "update"]:
            raise RegistryError(f"The first command for {repository} must update the complete flake lock")
        if mode == "plannotator" and (
            repository != "nix-config"
            or set(paths) != set(plannotator.PINS) | {"flake.lock"}
            or commands != [["nix", "flake", "update", plannotator.INPUT]]
        ):
            raise RegistryError("Plannotator must update only its declared pins and targeted Nix input")

        validated.append(entry)

    return validated


def select_repositories(registry: list[dict[str, Any]], target: str, mode: str = "all") -> list[dict[str, Any]]:
    selected = [
        entry
        for entry in registry
        if (target == "all" or entry["repository"] == target) and (mode == "all" or entry["mode"] == mode)
    ]
    if not selected:
        raise RegistryError(f"No update registered for repository {target} with mode {mode}")
    return selected


def changed_paths(checkout: Path) -> set[str]:
    tracked = subprocess.run(
        ["git", "diff", "--name-only", "--no-ext-diff"],
        cwd=checkout,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=checkout,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    return set(tracked) | set(untracked)


def update_repository(
    registry: list[dict[str, Any]], repository: str, checkout: Path, mode: str = "nix"
) -> list[str]:
    entry = select_repositories(registry, repository, mode)[0]
    if not checkout.is_dir():
        raise RegistryError(f"Checkout does not exist: {checkout}")

    revision = None
    if mode == "plannotator":
        revision = plannotator.prepare_update(checkout)
        if revision is None:
            return []

    for command in entry["commands"]:
        subprocess.run(command, cwd=checkout, check=True)

    changed = changed_paths(checkout)
    unexpected = sorted(changed - set(entry["paths"]))
    if unexpected:
        raise RegistryError(f"Update for {repository} changed unmanaged paths: {', '.join(unexpected)}")
    if revision is not None:
        plannotator.validate_lock(checkout, revision)
        if changed != set(entry["paths"]):
            raise RegistryError("Plannotator update did not change every coordinated pin and lock")
    return sorted(changed)


def parser() -> argparse.ArgumentParser:
    command_parser = argparse.ArgumentParser(description="Manage repository Nix update contracts")
    command_parser.add_argument(
        "--registry",
        type=Path,
        default=Path(__file__).with_name("repositories.json"),
    )
    subparsers = command_parser.add_subparsers(dest="command", required=True)

    matrix_parser = subparsers.add_parser("matrix", help="Emit a GitHub Actions matrix")
    matrix_parser.add_argument("--target", default="all")
    matrix_parser.add_argument("--mode", choices=("all", *MODES), default="all")

    update_parser = subparsers.add_parser("update", help="Run and validate one repository update")
    update_parser.add_argument("--repository", required=True)
    update_parser.add_argument("--checkout", type=Path, required=True)
    update_parser.add_argument("--mode", choices=MODES, default="nix")
    return command_parser


def main() -> int:
    arguments = parser().parse_args()
    try:
        registry = load_registry(arguments.registry)
        if arguments.command == "matrix":
            print(json.dumps({"include": select_repositories(registry, arguments.target, arguments.mode)}, separators=(",", ":")))
        else:
            changed = update_repository(registry, arguments.repository, arguments.checkout, arguments.mode)
            print(json.dumps({"repository": arguments.repository, "changed": changed}, separators=(",", ":")))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
