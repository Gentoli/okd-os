"""Shared resolver/render fixture for offline pipeline integration tests."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[1]
REV = "a" * 40
FORK = "b" * 40
DIGEST = "quay.io/okd/scos-content@sha256:" + "c" * 64
LEGACY_SEEDS = ("OS_SHA", "OC_SHA", "CRI_O_SHA", "CRI_TOOLS_SHA",
                "CRIO_CREDENTIAL_PROVIDER_SHA")
_DEFAULT = object()


def run(*args, cwd=ROOT, env=None, fail=False, inherit=True):
    process_env = None
    if env is not None:
        process_env = {**os.environ, **env} if inherit else dict(env)
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                            env=process_env)
    if bool(result.returncode) != fail:
        raise AssertionError(f"{args} returned {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result


def output(*args, **kwargs):
    return run(*args, **kwargs).stdout.strip()


def assignments(text):
    return dict(line.split("=", 1) for line in text.splitlines() if line)


def revision_for(result):
    return hashlib.sha1(result.encode()).hexdigest()


class PipelineFixture:
    """Resolve a target and render its workflow against a temporary directory."""

    def __init__(self, root, render_dir=None):
        self.root = Path(root)
        self.render_dir = Path(render_dir) if render_dir is not None else None
        self.env = dict(
            GITHUB_REPOSITORY="Gentoli/okd-os",
            GITHUB_SHA=REV,
            VM=DIGEST,
            BASE=DIGEST,
            COSA=DIGEST,
        )
        if self.render_dir is not None:
            self.env["RENDER_DIR"] = str(self.render_dir)
            self.workflow = self.render_dir / ".github/workflows/build.yaml"
        else:
            self.workflow = None
        self.render_count = 0
        self.outputs = None
        self.document = None
        self.revisions = {}
        self.results_dir = None
        self.stream = "c10s"

    def fixture(self, name, script):
        file = self.root / name
        file.write_text("#!/usr/bin/env bash\nset -eu\n" + script)
        file.chmod(0o755)

    def child_env(self, **extra):
        env = {**os.environ, **self.env, **extra}
        for name in LEGACY_SEEDS:
            env.pop(name, None)
        return env

    def install_fixtures(self, tag):
        self.fixture("gh", """if [[ $2 == */commits/* ]]; then echo "$GITHUB_SHA"; else
echo '[{"draft":false,"prerelease":false,"tag_name":"%s","body":"Pull From: %s"}]'
fi""" % (tag, DIGEST.replace("scos-content", "scos-release")))
        self.fixture("oc", """echo '{"references":{"spec":{"tags":[{"name":"stream-coreos","from":{"name":"%s"}}]}}}'""" % DIGEST)
        self.fixture("skopeo", """[[ $STREAM_FIXTURE != error ]] || exit 1
if [[ $* == *centos/centos* ]]; then printf 'sha256:%064d\\n' 1; exit 0; fi
echo "{\\"Labels\\":{\\"com.coreos.stream\\":\\"$STREAM_FIXTURE\\"}}" """)
        self.fixture("podman", 'echo "6.12.0-295.el$TEST_EL"')
        self.fixture("git", """[[ $1 == ls-remote ]]
if [[ $* == *c9s-sig-cloud-okd-4.22 ]]; then exit 2; fi
echo "$GITHUB_SHA" """)

    def resolve(self, target, mode="release", stream="c10s", fail=False):
        version = target.split("-")[0]
        tag = "4.22.3-okd-scos.10" if target == "4.22-c9s" else f"{version}.0-okd-scos.10"
        outputs_file = self.root / f"outputs-{target}-{mode}-{stream}"
        outputs_file.write_text("")
        self.install_fixtures(tag)
        env = self.child_env(
            PATH=f"{self.root}:{os.environ['PATH']}",
            BUILD_MODE=mode,
            GITHUB_OUTPUT=str(outputs_file),
            TEST_EL=target.split("-c")[1][:-1],
            STREAM_FIXTURE=stream,
        )
        run("kotlinr", "pipeline/resolve.main.kts", target, env=env, fail=fail,
            inherit=False)
        if fail:
            return None
        outputs = assignments(outputs_file.read_text())
        for sync in json.loads(outputs["syncs"])["include"]:
            name = sync["name"]
            outputs[name] = sync["request"]
            outputs[f"{name}_rule"] = sync["rule"]
            outputs[f"{name}_lock"] = sync["lock"]
            outputs[f"{name}_result"] = sync["result"]
        self.outputs = outputs
        self.stream = stream
        self.env["PINS"] = outputs["pins"]
        self.env["SOURCES_JSON"] = outputs["sources"]
        self.write_results(target, outputs)
        return outputs

    def write_results(self, target, outputs, directory=None, overrides=None,
                      omit_files=(), extra=None, invalid=None):
        overrides = overrides or {}
        extra = extra or {}
        invalid = invalid or {}
        directory = Path(directory) if directory is not None else (
            self.root / f"sync-results-{target}")
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True)
        revisions = {}
        for sync in json.loads(outputs["syncs"])["include"]:
            component = sync["name"]
            result = sync["result"]
            if component in omit_files:
                continue
            if component in invalid:
                text = invalid[component]
            else:
                value = overrides.get(component, revision_for(result))
                revisions[component] = value
                text = value + "\n"
            (directory / f"{result}.sha").write_text(text)
        for relative, text in extra.items():
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.revisions = revisions
        self.results_dir = directory
        self.env["SYNC_RESULTS_DIR"] = str(directory)
        return directory

    def render(self, target, outputs=None, results_dir=_DEFAULT, fail=False,
               extra_env=None, render_dir=_DEFAULT, lint=True):
        if outputs is None:
            outputs = self.outputs
            if outputs is None:
                raise AssertionError("resolve() must run before render()")
        if results_dir is _DEFAULT:
            if outputs is self.outputs and self.results_dir is not None:
                results_dir = self.results_dir
            else:
                results_dir = self.root / f"sync-results-{target}"
        if render_dir is _DEFAULT:
            if self.render_dir is not None:
                out = self.render_dir
            else:
                self.render_count += 1
                out = self.root / f"render-{self.render_count}"
        else:
            out = Path(render_dir)
        out.mkdir(parents=True, exist_ok=True)
        workflow = out / ".github/workflows/build.yaml"
        workflow.parent.mkdir(parents=True, exist_ok=True)
        self.workflow = workflow
        env_overrides = dict(
            PATH=f"{self.root}:{os.environ['PATH']}",
            TARGET=target,
            RENDER_DIR=str(out),
            PINS=outputs["pins"],
            SOURCES_JSON=outputs["sources"],
            TEST_EL=target.split("-c")[1][:-1],
            STREAM_FIXTURE=self.stream,
        )
        if results_dir is not None:
            env_overrides["SYNC_RESULTS_DIR"] = str(results_dir)
        if extra_env:
            env_overrides.update(extra_env)
        env = self.child_env(**env_overrides)
        if results_dir is None:
            env.pop("SYNC_RESULTS_DIR", None)
        process = run("kotlinr", "pipeline/build.main.kts", target, env=env,
                      fail=fail, inherit=False)
        if fail:
            if workflow.exists():
                raise AssertionError(f"Unexpected workflow rendered: {workflow}")
            return process
        if lint:
            run("actionlint", workflow)
        self.document = yaml.safe_load(workflow.read_text())
        return self.document
