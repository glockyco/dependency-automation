from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import plannotator
from automation import load_registry, select_repositories, update_repository

OLD = "a" * 40
NEW = "b" * 40
OTHER = "c" * 40
NOW = datetime.fromisoformat("2026-12-01T12:00:00+00:00")
AGED = "2026-11-28T12:00:00Z"
YOUNG = "2026-11-28T12:00:01Z"
NIX_UPDATE = ["nix", "flake", "update", "plannotator-packages"]


def release(version="0.29.7", published=AGED, asset=plannotator.WINDOWS_ASSET):
    return {
        "tag_name": f"v{version}", "draft": False, "prerelease": False,
        "published_at": published, "assets": [{"name": asset, "state": "uploaded"}],
    }


def vendor_url(revision):
    return f"https://raw.githubusercontent.com/{plannotator.VENDOR}/{revision}/{plannotator.VENDOR_MANIFEST}"


class PlannotatorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.registry = load_registry(Path(__file__).resolve().parents[1] / "repositories.json")
        self.initial = {
            "flake.nix": f'    plannotator-packages.url = "github:numtide/llm-agents.nix/{OLD}";\n',
            "README.md": "## OMP\n\nomp plugin install @plannotator/pi-extension@0.29.6\n",
            plannotator.INSTALLER: "pwsh -NoProfile -Command { & ([scriptblock]::Create((Invoke-RestMethod https://plannotator.ai/install.ps1))) -Version v0.29.6 -VerifyAttestation }\n",
            "flake.lock": self.lock_contents(OLD),
        }
        for path, content in self.initial.items():
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content.encode())

    @staticmethod
    def lock_contents(revision):
        selection = {"type": "github", "owner": "numtide", "repo": "llm-agents.nix", "rev": revision}
        return json.dumps({"root": "root", "nodes": {
            "root": {"inputs": {"plannotator-packages": "vendor"}},
            "vendor": {"original": selection, "locked": selection},
        }})

    def metadata(self):
        return {
            plannotator.RELEASES_URL: [release()],
            plannotator.EXTENSION_URL: {"versions": {"0.29.7": {}}, "time": {"0.29.7": AGED}},
            plannotator.HISTORY_URL: [{"sha": NEW}, {"sha": OLD}],
            vendor_url(NEW): {"version": "0.29.7"},
        }

    def test_incomplete_or_young_release_leaves_every_pin_untouched(self):
        for case in ("young release", "missing asset", "missing npm", "young npm", "missing Mac"):
            with self.subTest(case=case):
                metadata = self.metadata()
                if case == "young release":
                    metadata[plannotator.RELEASES_URL] = [release(published=YOUNG)]
                elif case == "missing asset":
                    metadata[plannotator.RELEASES_URL] = [release(asset="plannotator-win32-arm64.exe")]
                elif case == "missing npm":
                    metadata[plannotator.EXTENSION_URL]["versions"] = {}
                elif case == "young npm":
                    metadata[plannotator.EXTENSION_URL]["time"]["0.29.7"] = YOUNG
                else:
                    metadata[vendor_url(NEW)] = {"version": "0.29.8"}
                with patch.object(plannotator, "_get_json", side_effect=metadata.__getitem__):
                    self.assertIsNone(plannotator.prepare_update(self.root, NOW))
                self.assertEqual(self.initial, {path: (self.root / path).read_bytes().decode() for path in self.initial})

    def test_updates_all_pins_at_the_age_boundary_and_requires_matching_lock(self):
        metadata = self.metadata()
        metadata[plannotator.RELEASES_URL].insert(0, release("0.29.10", published=YOUNG))
        metadata[plannotator.HISTORY_URL].insert(0, {"sha": OTHER})
        metadata[vendor_url(OTHER)] = {"version": "0.29.10"}
        for command in (
            ["git", "init", "-q"],
            ["git", "add", "."],
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", "commit", "-qm", "Initial"],
        ):
            subprocess.run(command, cwd=self.root, check=True)

        run = subprocess.run
        prepare = plannotator.prepare_update

        def run_with_nix(command, **kwargs):
            if command[0] == "nix":
                self.assertEqual(command, NIX_UPDATE)
                (self.root / "flake.lock").write_bytes(self.lock_contents(NEW).encode())
                return None
            return run(command, **kwargs)

        with (
            patch.object(plannotator, "_get_json", side_effect=metadata.__getitem__),
            patch.object(plannotator, "prepare_update", side_effect=lambda root: prepare(root, NOW)),
            patch("automation.subprocess.run", side_effect=run_with_nix),
        ):
            paths = update_repository(self.registry, "nix-config", self.root, "plannotator")
        self.assertEqual(paths, sorted(self.initial))
        self.assertEqual((self.root / "flake.nix").read_bytes().decode(), self.initial["flake.nix"].replace(OLD, NEW))
        for path in ("README.md", plannotator.INSTALLER):
            self.assertEqual((self.root / path).read_bytes().decode(), self.initial[path].replace("0.29.6", "0.29.7"))
        with self.assertRaisesRegex(ValueError, "does not select"):
            plannotator.validate_lock(self.root, OLD)

    def test_routine_lock_job_cannot_claim_pin_files(self):
        [entry] = select_repositories(self.registry, "nix-config", "nix")
        self.assertEqual(entry["paths"], ["flake.lock"])
        self.assertEqual(entry["commands"], [NIX_UPDATE[:3]])
        [release_entry] = select_repositories(self.registry, "nix-config", "plannotator")
        self.assertNotEqual(entry["branch"], release_entry["branch"])
