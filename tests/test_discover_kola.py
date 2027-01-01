"""Manual Kola discovery skips stream inspections while release discovery keeps them."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
REV = "a" * 40
PAYLOAD = "quay.io/okd/scos-release@sha256:" + "c" * 64
NODE = "quay.io/okd/scos-content@sha256:" + "d" * 64
TOOLKIT = "quay.io/okd/driver-toolkit@sha256:" + "e" * 64
TEST_NODE = "ghcr.io/gentoli/stream-coreos@sha256:" + "f" * 64


def run(*args, cwd=ROOT, env=None, fail=False):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                            env={**os.environ, **(env or {})})
    if bool(result.returncode) != fail:
        raise AssertionError(f"{args} returned {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result


def assignments(text):
    return dict(line.split("=", 1) for line in text.splitlines() if line)


class DiscoverKola(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / "skopeo.log"
        self.fixture("gh", """if [[ $2 == */commits/* ]]; then echo "$GITHUB_SHA"; else
echo '%s'
fi""" % json.dumps([{
            "draft": False,
            "prerelease": False,
            "tag_name": "4.22.0-okd-scos.10",
            "body": f"Pull From: {PAYLOAD}",
        }]))
        payload = {"references": {"spec": {"tags": [
            {"name": "stream-coreos", "from": {"name": NODE}},
            {"name": "driver-toolkit", "from": {"name": TOOLKIT}},
        ]}}}
        self.fixture("oc", "echo '%s'" % json.dumps(payload))
        self.fixture("git", """[[ $1 == ls-remote ]] || exit 1
echo "$GITHUB_SHA" """)
        self.env = dict(
            GITHUB_SHA=REV,
            BUILD_MODE="kola",
            SKOPEO_LOG=str(self.log),
        )

    def fixture(self, name, script):
        file = self.root / name
        file.write_text("#!/usr/bin/env bash\nset -eu\n" + script)
        file.chmod(0o755)

    def child_env(self, **extra):
        return {
            **self.env,
            **extra,
            "PATH": f"{self.root}:{os.environ['PATH']}",
        }

    def failing_skopeo(self):
        self.fixture("skopeo", """printf '%s\\n' "$*" >> "$SKOPEO_LOG"
echo "registry unavailable" >&2
exit 1""")

    def unlabelled_skopeo(self):
        self.fixture("skopeo", """printf '%s\\n' "$*" >> "$SKOPEO_LOG"
echo '{"Labels":{}}'""")

    def discover(self, mode, fail=False):
        return run("python3", "scripts/discover.py", "4.22",
                   env=self.child_env(BUILD_MODE=mode), fail=fail)

    def test_kola_discovery_skips_both_stream_inspections(self):
        self.failing_skopeo()
        result = self.discover("kola")
        outputs = assignments(result.stdout)
        self.assertEqual(outputs["PAYLOAD"], PAYLOAD)
        self.assertEqual(outputs["UPSTREAM"], NODE)
        self.assertEqual(outputs["TOOLKIT"], TOOLKIT)
        self.assertEqual(outputs["NODE_STREAM"], "")
        self.assertEqual(outputs["DTK_STREAM"], "")
        self.assertFalse(self.log.exists())

    def test_kola_discovery_skips_missing_stream_label_check(self):
        self.unlabelled_skopeo()
        outputs = assignments(self.discover("kola").stdout)
        self.assertEqual(outputs["NODE_STREAM"], "")
        self.assertEqual(outputs["DTK_STREAM"], "")
        self.assertFalse(self.log.exists())

    def test_release_discovery_rejects_failed_node_lookup(self):
        self.failing_skopeo()
        result = self.discover("release", fail=True)
        self.assertIn("registry unavailable", result.stderr)
        self.assertIn(NODE, self.log.read_text())

    def test_release_discovery_rejects_missing_node_stream_label(self):
        self.unlabelled_skopeo()
        result = self.discover("release", fail=True)
        self.assertIn("Missing node stream label", result.stderr)
        self.assertIn(NODE, self.log.read_text())

    def test_manual_resolution_renders_supplied_node_without_inspection(self):
        self.failing_skopeo()
        outputs_file = self.root / "outputs"
        outputs_file.write_text("")
        resolve_env = self.child_env(
            BUILD_MODE="kola",
            GITHUB_OUTPUT=str(outputs_file),
            TEST_NODE=TEST_NODE,
        )
        run("kotlinr", "pipeline/resolve.main.kts", "4.22-c9s", env=resolve_env)
        outputs = assignments(outputs_file.read_text())
        self.assertEqual(outputs["strategy"], "kola")
        pins = json.loads(outputs["pins"])
        self.assertEqual(pins["STRATEGY"], "kola")
        self.assertEqual(pins["PAYLOAD"], PAYLOAD)
        self.assertEqual(pins["UPSTREAM"], NODE)
        self.assertEqual(pins["TEST_NODE"], TEST_NODE)
        self.assertFalse(self.log.exists())

        render_dir = self.root / "render"
        (render_dir / ".github/workflows").mkdir(parents=True)
        render_env = self.child_env(
            BUILD_MODE="kola",
            RENDER_DIR=str(render_dir),
            PINS=outputs["pins"],
            SOURCES_JSON=outputs["sources"],
            GITHUB_REPOSITORY="Gentoli/okd-os",
            VM=PAYLOAD,
            BASE=PAYLOAD,
            COSA=PAYLOAD,
        )
        run("kotlinr", "pipeline/build.main.kts", "4.22-c9s", env=render_env)
        workflow = render_dir / ".github/workflows/build.yaml"
        run("actionlint", workflow)
        document = yaml.safe_load(workflow.read_text())
        jobs = document["jobs"]
        self.assertEqual(list(jobs), ["kola"])
        self.assertEqual(jobs["kola"]["env"]["NODE"], TEST_NODE)
        self.assertEqual(document["env"]["UPSTREAM"], NODE)
        commands = [step["run"] for step in jobs["kola"]["steps"] if "run" in step]
        self.assertIn("just kola fetch-oci upstream && just kola run upstream", commands)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
