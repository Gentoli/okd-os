"""Manual Kola node input validation checks."""
import os
from pathlib import Path
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/hydrate.yaml"
DIGEST = "sha256:" + "a" * 64
VALID = "ghcr.io/gentoli/stream-coreos@" + DIGEST


def validation_step():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["select"]["steps"]
    matches = [step for step in steps if "NODE" in (step.get("env") or {})]
    if len(matches) != 1:
        raise AssertionError(f"expected one node validation step, found {len(matches)}")
    return matches[0]["run"]


class ManualInputValidation(unittest.TestCase):
    def validate(self, node, target="4.22-c9s"):
        env = dict(os.environ, NODE=node, TARGET=target)
        return subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", validation_step()],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env=env,
        )

    def test_pinned_ghcr_node_accepted(self):
        result = self.validate(VALID)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_lookalike_hostname_rejected(self):
        result = self.validate("ghcrxio/gentoli/stream-coreos@" + DIGEST)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pinned GHCR node image", result.stderr)

    def test_unpinned_tag_rejected(self):
        result = self.validate("ghcr.io/gentoli/stream-coreos:latest")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pinned GHCR node image", result.stderr)

    def test_all_targets_rejected(self):
        result = self.validate(VALID, target="all")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("single target", result.stderr)


if __name__ == "__main__":
    unittest.main()
