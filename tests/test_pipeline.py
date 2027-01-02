"""Offline integration checks. Git, Kotlin, workflow-kt, jq and actionlint are real."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml

from pipeline_fixture import (
    DIGEST, FORK, REV, ROOT, PipelineFixture, assignments, output as run,
)

MIRROR_URL = "https://github.com/Gentoli/okd-os-mirrors.git"
EXPECTED_REVISIONS = {
    "okd/os-4.20": "9fcced65b09f0e5ecd9180fae5934d0ad5e62c04",
    "okd/os-4.22": "a16a8ed5235b2a7b06e75139c21abc0e9bf104d1",
    "rpms/crio-credential-provider-4.22": "d14abf1a98e8067ef96bcd5528bc09d8a16f95d0",
    "rpms/oc-4.20": "330e4d39de7878e3a4385eefca66562c5f723ca7",
    "rpms/oc-4.22": "9bc6f3a173b02f0abe1ed99eaca855f45968cd14",
}
spec = importlib.util.spec_from_file_location("repository", ROOT / "scripts/runtime/repository.py")
repository = importlib.util.module_from_spec(spec)
spec.loader.exec_module(repository)


class Pipeline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pipeline = PipelineFixture(self.root, render_dir=self.root)
        self.env = self.pipeline.env
        self.workflow = self.pipeline.workflow
        self.workflow.parent.mkdir(parents=True)

    def fixture(self, name, script):
        self.pipeline.fixture(name, script)

    def resolve(self, target, mode="release", stream="c10s", fail=False):
        return self.pipeline.resolve(target, mode=mode, stream=stream, fail=fail)

    def render(self, target):
        return self.pipeline.render(target)["jobs"]

    def check_workflow_concurrency(self):
        document = yaml.safe_load(self.workflow.read_text())
        self.assertEqual(document["concurrency"]["group"], "build-${{ github.ref_name }}")
        self.assertIs(document["concurrency"]["cancel-in-progress"], False)
        return document["concurrency"]["group"]

    def effective_concurrency(self, mode, target):
        group = self.check_workflow_concurrency()
        branch = run("just", "--justfile", "scripts/dispatch.just", "--evaluate", "branch",
                     env={"BUILD_MODE": mode, "TARGET": target})
        self.assertTrue(branch.startswith("refs/heads/rendered/"), branch)
        return group.replace("${{ github.ref_name }}", branch.removeprefix("refs/heads/"))

    def check_recipes(self, jobs, version, oc_version=None):
        oc_version = oc_version or version + ".0"
        openshift = {
            "kubernetes": ("kubernetes", "openshift.spec", "openshift-hack/build-rpms.sh"),
            "oc": ("oc", "oc.spec", "make rpm-build"),
            "ecr-credential-provider": ("cloud-provider-aws", "ecr-credential-provider.spec",
                                        "just --justfile ../justfile provider build"),
            "acr-credential-provider": ("cloud-provider-azure", "acr-credential-provider.spec",
                                        "just --justfile ../justfile provider build"),
            "gcr-credential-provider": ("cloud-provider-gcp", "gcr-credential-provider.spec",
                                        "just --justfile ../justfile provider build"),
        }
        if version == "4.22":
            openshift["crio-credential-provider"] = (
                "crio-credential-provider", "crio-credential-provider.spec",
                "just --justfile ../justfile provider build")
        for name, (repo, spec, command) in openshift.items():
            job = jobs["rpm-" + name]
            self.assertEqual(job["env"]["SPEC"], spec)
            source, = [s["with"] for s in job["steps"] if s.get("with", {}).get("path") == "source"]
            maintained = name in {"oc", "crio-credential-provider"}
            expected = self.pipeline.revisions[name] if maintained else REV
            self.assertEqual(source["repository"], "gentoli/okd-os-mirrors")
            self.assertEqual(source["ref"], expected)
            self.assertEqual(source["ref"], job["env"]["SOURCE_SHA"])
            if maintained:
                self.assertEqual(job["env"]["SOURCE_BASE"], REV)
            commands = "\n".join(s.get("run", "") for s in job["steps"])
            self.assertIn(command, commands)
            if name == "oc":
                verify = 'grep -Fx "openshift-clients $RPM_VERSION"'
                self.assertIn("rpm -qp --qf '%{NAME} %{VERSION}\\n' _output/rpms/*/*.rpm |",
                              commands)
                self.assertIn(verify, commands)
                self.assertLess(commands.index("make rpm-build"), commands.index(verify))
            self.assertNotIn(" apply ", commands)
            if name not in {"kubernetes", "oc"}:
                self.assertTrue(any(s.get("uses") == "extractions/setup-just@v4"
                                    for s in job["steps"]))
            for step in job["steps"]:
                if "run" in step:
                    run("bash", "-n", "-c", step["run"])
        oc_job = jobs["rpm-oc"]
        verify_step = next(index for index, step in enumerate(oc_job["steps"])
                           if 'grep -Fx "openshift-clients $RPM_VERSION"'
                           in step.get("run", ""))
        upload_step = next(index for index, step in enumerate(oc_job["steps"])
                           if step.get("uses") == "actions/upload-artifact@v7")
        self.assertLess(verify_step, upload_step)
        self.assertEqual(oc_job["env"]["RPM_VERSION"], oc_version)
        oc_revision = self.pipeline.revisions["oc"]
        self.assertEqual(oc_job["env"]["SOURCE_GIT_TAG"],
                         f"v{oc_version}-{oc_revision[:7]}")
        for name in ("cri-o", "cri-tools", "conmon-rs"):
            job = jobs["rpm-" + name]
            self.assertEqual(job["env"]["SPEC"], f"SPECS/{name}.spec")
            self.assertIn("just sig build", [step.get("run") for step in job["steps"]])
            self.assertTrue(any(s.get("uses") == "extractions/setup-just@v4"
                                for s in job["steps"]))

    def check_repository_artifact(self, jobs):
        upload, = [step for step in jobs["repository"]["steps"]
                   if step.get("uses") == "actions/upload-artifact@v7"
                   and step.get("with", {}).get("name") == "repo"]
        self.assertTrue(upload.get("id"))
        source = f"${{{{ steps.{upload['id']}.outputs.artifact-id }}}}"
        output, = [(name, value) for name, value in jobs["repository"]["outputs"].items()
                   if value == source]
        artifact_id = f"${{{{ needs.repository.outputs.{output[0]} }}}}"
        for job_id in ("install", "compose"):
            steps = jobs[job_id]["steps"]
            download_index, = [index for index, step in enumerate(steps)
                               if step.get("uses") == "actions/download-artifact@v8"
                               and step.get("with", {}).get("path") == "repo"]
            download = steps[download_index]
            self.assertEqual(download["with"].get("artifact-ids"), artifact_id)
            self.assertEqual(download["with"].get("path"), "repo")
            self.assertNotIn("name", download["with"])
            guards = [step for step in steps[:download_index]
                      if step.get("run") == 'test -n "$ARTIFACT_ID"'
                      and step.get("env", {}).get("ARTIFACT_ID") == artifact_id]
            self.assertTrue(guards, f"{job_id} does not guard the repository artifact ID")
        self.assertIn("repository", jobs["compose"]["needs"])
        self.assertIn("install", jobs["compose"]["needs"])

    def check_evidence_uploads(self, jobs):
        for job_id, job in jobs.items():
            for step in job["steps"]:
                if step.get("uses") != "actions/upload-artifact@v7":
                    continue
                name = step["with"]["name"]
                if name in {"rpm-report", "composition"}:
                    self.assertEqual(step.get("if"), "!cancelled()", f"{job_id} {name}")
                elif name == "kola-results":
                    self.assertEqual(step.get("if"), "always()", f"{job_id} {name}")
                else:
                    self.assertNotIn("if", step, f"{job_id} {name}")
        for job_id in ("compose", "node", "toolkit", "promote"):
            if job_id not in jobs:
                continue
            self.assertNotIn("if", jobs[job_id])
            for step in jobs[job_id]["steps"]:
                if step.get("id") == "push" or step.get("run") == "just promote run":
                    self.assertNotIn("if", step)

    def test_target_graphs(self):
        for target, count in [("4.22-c9s", 9), ("4.20-c9s", 8), ("4.22-c10s", 0)]:
            with self.subTest(target=target):
                outputs = self.resolve(target)
                if target == "4.22-c9s":
                    for package in ("cri-o", "cri-tools"):
                        rule = json.loads(outputs[f"{package}_rule"])
                        self.assertEqual(rule["kind"], "sig-rpm")
                        self.assertEqual(rule["references"], {
                            "c9s": f"upstream/CentOS/cloud/rpms/{package}/c9s-sig-cloud-okd-4.20",
                            "c10s": f"upstream/CentOS/cloud/rpms/{package}/c10s-sig-cloud-okd-4.20"})
                        self.assertIn(f"SPECS/{package}.spec", rule["paths"])
                        self.assertEqual(outputs[f"{package}_lock"], f"rpms/{package}-el9-4.22")
                        self.assertEqual(outputs[f"{package}_result"], f"4.22-c9s-{package}")
                jobs = self.render(target)
                self.check_workflow_concurrency()
                self.check_evidence_uploads(jobs)
                for job_id in ("node", "toolkit"):
                    job_outputs = jobs[job_id].get("outputs", {})
                    self.assertEqual(job_outputs.get("image"), "${{ steps.push.outputs.image }}")
                    self.assertNotIn("kernel", job_outputs)
                if "compose" in jobs:
                    self.assertEqual(jobs["compose"]["outputs"]["image"],
                                     "${{ steps.push.outputs.image }}")
                    self.assertEqual(jobs["compose"]["outputs"]["kernel"],
                                     "${{ steps.push.outputs.kernel }}")
                if target == "4.22-c9s":
                    document = yaml.safe_load(self.workflow.read_text())
                    triggers = document.get("on", document.get(True))
                    self.assertIn("push", triggers)
                    self.assertEqual(triggers["push"]["branches"], ["rendered/**"])
                    self.assertNotIn("workflow_dispatch", triggers)
                rpm = {job for job in jobs if job.startswith("rpm-")}
                self.assertEqual(len(rpm), count)
                self.assertEqual(set(jobs["promote"]["needs"]), {"node", "toolkit", "kola", "match"})
                self.assertEqual(jobs["kola"]["needs"], ["node"])
                if count:
                    version = target.split("-")[0]
                    self.check_recipes(jobs, version,
                                       "4.22.3" if target == "4.22-c9s" else None)
                    for job_id in ("install", "node", "toolkit", "match", "promote", "kola"):
                        self.assertTrue(any(s.get("uses") == "extractions/setup-just@v4"
                                            for s in jobs[job_id]["steps"]))
                    self.assertEqual(jobs["install"]["steps"][-2]["run"], "just install run")
                    self.assertEqual(jobs["node"]["steps"][-1]["run"], "just image build node")
                    self.assertEqual(jobs["toolkit"]["steps"][-1]["run"], "just image build toolkit")
                    self.assertEqual(jobs["match"]["steps"][-1]["run"], "just check-kernel check")
                    self.assertEqual(jobs["promote"]["steps"][-1]["run"], "just promote run")
                    for job_id in ("repository", "compose"):
                        os_checkout, = [s["with"] for s in jobs[job_id]["steps"]
                                        if s.get("with", {}).get("path") == "os"]
                        self.assertEqual(os_checkout["repository"], "gentoli/okd-os-mirrors")
                        self.assertEqual(os_checkout["ref"], self.pipeline.revisions["os"])
                    kola_steps = [s for s in jobs["kola"]["steps"] if "run" in s]
                    kola_commands = [s["run"] for s in kola_steps]
                    comparison = "just kola fetch-oci upstream && just kola run upstream"
                    self.assertEqual(kola_commands, [
                        "just kola setup-host",
                        "just kola setup-workdir",
                        "just kola login",
                        "just kola fetch-oci okd",
                        "just kola fetch-vm",
                        "just kola run okd",
                        comparison,
                    ])
                    for step in kola_steps:
                        if step["run"] == comparison:
                            self.assertIs(step.get("continue-on-error"), True)
                        else:
                            self.assertNotIn("continue-on-error", step)
                    self.assertEqual(outputs["oc"], f"https://github.com/openshift/oc.git release-{version} {REV} rpms/oc-{version}")
                    self.assertEqual("crio-credential-provider" in outputs, count == 9)
                    self.assertIn("os", outputs)
                    self.assertEqual(set(jobs["repository"]["needs"]), rpm)
                    self.assertEqual(jobs["install"]["needs"], ["repository"])
                    self.assertEqual(set(jobs["compose"]["needs"]), {"repository", "install"})
                    self.check_repository_artifact(jobs)
                    for job in ("node", "toolkit"):
                        self.assertEqual(jobs[job]["needs"], ["compose"])
                    if count == 9:
                        self.assertIn("cri-o", outputs)
                        self.assertEqual(jobs["rpm-cri-o"]["env"]["SOURCE_SHA"],
                                         self.pipeline.revisions["cri-o"])
                        self.assertEqual(jobs["rpm-conmon-rs"]["env"]["SOURCE_SHA"], REV)
                        first = self.workflow.read_bytes()
                        self.render(target)
                        self.assertEqual(first, self.workflow.read_bytes())
                        original_sha = self.env["GITHUB_SHA"]
                        try:
                            self.env["GITHUB_SHA"] = "d" * 40
                            self.render(target)
                            self.assertEqual(first, self.workflow.read_bytes())
                        finally:
                            self.env["GITHUB_SHA"] = original_sha
                        for key in ("SOURCES_JSON", "PINS"):
                            run("kotlinr", "pipeline/build.main.kts", target, env={**self.env, key: ""}, fail=True)
                else:
                    self.assertNotIn("os", outputs)
                    self.assertNotIn("oc", outputs)
                    self.assertNotIn("crio-credential-provider", outputs)
                    self.assertNotIn("cri-o", outputs)
                    self.assertNotIn("compose", jobs)
                    self.assertNotIn("repository", jobs)

        # Release compose and reuse share the rendered/<target> branch while
        # manual modes use their own branches and concurrency groups.
        self.resolve("4.22-c9s", stream="c10s")
        self.render("4.22-c9s")
        release_compose = self.effective_concurrency("release", "4.22-c9s")
        self.assertEqual(release_compose, "build-rendered/4.22-c9s")
        self.resolve("4.22-c9s", stream="c9s")
        self.render("4.22-c9s")
        release_reuse = self.effective_concurrency("release", "4.22-c9s")
        self.assertEqual(release_reuse, release_compose)
        manual = {mode: self.effective_concurrency(mode, "4.22-c9s")
                  for mode in ("rpms", "kola")}
        self.assertEqual(manual, {
            "rpms": "build-rendered/rpms-4.22-c9s",
            "kola": "build-rendered/kola-4.22-c9s",
        })
        self.assertEqual(len({release_compose, *manual.values()}), 3)

    def test_skip_and_lookup_failure(self):
        self.assertEqual(self.resolve("4.22-c10s", stream="c9s")["strategy"], "skip")
        self.resolve("4.22-c9s", stream="error", fail=True)

    def test_just_formatting(self):
        paths = [ROOT / "justfile", *sorted((ROOT / "scripts").glob("*.just")),
                 *sorted((ROOT / "scripts/runtime").glob("*.just"))]
        for path in paths:
            run("just", "--fmt", "--check", "--justfile", str(path))

    def test_mirror_plan(self):
        lines = run("kotlinr", "pipeline/mirrors.main.kts", "--list").splitlines()
        sources = {(line.split("\t")[2], line.split("\t")[3]) for line in lines}
        self.assertIn(("upstream/openshift/os/release-4.22", "required"), sources)
        self.assertIn(("upstream/openshift/oc/release-4.20", "required"), sources)
        self.assertIn(("upstream/CentOS/cloud/rpms/cri-o/c10s-sig-cloud-okd-4.22", "required"), sources)
        self.assertIn(("upstream/CentOS/cloud/rpms/cri-o/c9s-sig-cloud-okd-4.22", "optional"), sources)
        self.assertIn(("upstream/openshift/kubernetes/release-4.20", "required"), sources)
        self.assertIn(("upstream/CentOS/cloud/rpms/conmon-rs/c10s-sig-cloud", "required"), sources)

    def test_manual_kola(self):
        self.env["TEST_NODE"] = "ghcr.io/gentoli/stream-coreos@sha256:" + "e" * 64
        outputs = self.resolve("4.22-c9s", mode="kola")
        self.assertNotIn("os", outputs)
        jobs = self.render("4.22-c9s")
        self.assertEqual(list(jobs), ["kola"])
        self.assertEqual(jobs["kola"]["env"]["NODE"], self.env["TEST_NODE"])
        self.check_workflow_concurrency()

    def test_manual_rpm(self):
        outputs = self.resolve("4.22-c10s", mode="rpms")
        self.assertIn("rpms/oc-4.22", outputs["oc"])
        self.assertIn("rpms/crio-credential-provider-4.22", outputs["crio-credential-provider"])
        oc_rule = json.loads(outputs["oc_rule"])
        self.assertEqual(oc_rule["target"], "rpms/oc-4.22")
        self.assertEqual(oc_rule["kind"], "openshift-rpm")
        self.assertEqual(oc_rule["paths"], ["oc.spec"])
        self.assertEqual(oc_rule["url"], "https://github.com/Gentoli/okd-os-mirrors.git")
        self.assertEqual(oc_rule["branch"], "upstream/openshift/oc/release-4.22")
        self.assertEqual(oc_rule["upstreamUrl"], "https://github.com/openshift/oc.git")
        self.assertEqual(outputs["oc_result"], "4.22-c10s-oc")
        provider_rule = json.loads(outputs["crio-credential-provider_rule"])
        self.assertEqual(provider_rule["paths"], ["crio-credential-provider.spec"])
        jobs = self.render("4.22-c10s")
        self.check_recipes(jobs, "4.22")
        self.check_evidence_uploads(jobs)
        self.assertIn("install", jobs)
        self.assertNotIn("promote", jobs)
        self.check_workflow_concurrency()

    def write_policy_fixture(self):
        # Offline OS policy fixture; mirrors tests/test_c1.py.
        (self.root / "c9s.repo").write_text("""\
[c9s-baseos]
name=CentOS Stream 9 - BaseOS
baseurl=https://example.invalid/%{releasever}/BaseOS
gpgcheck=1
enabled=1

[c9s-appstream]
name=CentOS Stream 9 - AppStream
baseurl=https://example.invalid/%{releasever}/AppStream
gpgcheck=1
enabled=1

[c9s-sig-nfv]
name=CentOS Stream 9 - SIG NFV
baseurl=https://example.invalid/%{releasever}/NFV
gpgcheck=1
enabled=1
""")
        (self.root / "packages-openshift.yaml").write_text("""\
metadata:
  ocp_version: "4.22"

conditional-include:
  - if:
    - osversion != "rhel-9.6"
    - osversion != "centos-9"
    include:
      repos: [ENOEXIST]
  - if: osversion == "centos-10"
    include:
      repos: [c10s-baseos, c10s-extra]
  - include:  # reordered: include appears before if
      repos:
        - c9s-appstream  # inline comment
        - c9s-baseos
        - c9s-sig-nfv
        - okd-rpm-build
    if: osversion == "centos-9"
packages:
  - cri-o cri-tools
  - openshift-clients openshift-kubelet
""")

    def test_os_and_repository_policy(self):
        self.write_policy_fixture()
        cfg = repository.policy(repository.SIG, self.root)
        expected = {"okd-rpm-build", "c9s-baseos", "c9s-appstream", "c9s-sig-nfv"}
        self.assertEqual(set(cfg.sections()), expected)
        self.assertEqual(cfg["c9s-baseos"]["baseurl"],
                         "https://example.invalid/%{releasever}/BaseOS")
        self.assertNotIn("c9s-sig-cloud-okd", cfg)
        for section in cfg.sections():
            field = "includepkgs" if section == "okd-rpm-build" else "excludepkgs"
            self.assertEqual(set(cfg[section][field].split(",")), repository.SIG)

    def test_fork_maintenance(self):
        repo = self.root / "repo"
        repo.mkdir()

        def git(*args):
            return run("git", *args, cwd=repo)

        def commit(name, file):
            (repo / file).write_text(name)
            git("add", file)
            git("commit", "-qm", name)
            head = git("rev-parse", "HEAD")
            if git("branch", "--show-current") == "main":
                git("branch", "-f", "upstream/coreos/rhel-coreos-config/main", head)
            return head

        git("init", "-q", "-b", "main")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.org")
        url = "https://github.com/coreos/rhel-coreos-config.git"
        mirror = "https://github.com/Gentoli/okd-os-mirrors.git"
        env = dict(self.env, FORK_URL=str(repo), GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1",
                   PATH=f"{self.root}:{os.environ['PATH']}", GIT_CONFIG_COUNT="2",
                   GIT_CONFIG_KEY_0=f"url.{repo}.insteadOf", GIT_CONFIG_VALUE_0=url,
                   GIT_CONFIG_KEY_1=f"url.{repo}.insteadOf", GIT_CONFIG_VALUE_1=mirror,
                   GIT_ALLOW_PROTOCOL="file")
        self.fixture("copilot", r"""
[[ $1 == -p && $2 == *"CentOS Stream CoreOS base"* && $2 == *"PATCH/"* ]]
case "$SCENARIO" in
    broken) echo 'COMMIT_OIDS: NONE'; exit ;;
    missing) echo "COMMIT_OIDS: $(git rev-parse HEAD)"; exit ;;
    unexpected) echo "bad" > workflow; git add workflow; git commit -qm bad ;;
    *) git cherry-pick previous || {
        [[ $SCENARIO == conflict ]]
        echo resolved > manifest-el9-shared.yaml
        git add manifest-el9-shared.yaml
        git cherry-pick --continue
    } ;;
esac
echo "COMMIT_OIDS: $(git rev-list --reverse upstream..HEAD | paste -sd' ')"
""")

        def phase(folder, name, fail=False, **extra):
            out = self.root / "output"
            out.write_text("")
            opts = dict(env, RUNNER_TEMP=str(folder), GITHUB_OUTPUT=str(out), **extra)
            run("python3", "scripts/sync.py", name, env=opts, fail=fail)
            return assignments(out.read_text())

        def maintain(scenario, base):
            env.update(SCENARIO=scenario, REQUEST=f"{url} main {base} coreos/c9s")
            work = self.root / scenario
            plan = phase(work, "prepare")
            self.assertEqual(plan["update"], "false" if scenario == "current" else "true")
            if scenario != "current":
                phase(work, "agent", OLD=plan["old"], MARKER=plan["marker"], fail=scenario == "broken")
                if scenario == "broken":
                    return
                if scenario == "tampered":
                    (work / "proposal/commits").write_text(REV)
            verified = phase(work, "verify", EXPECTED_OLD=plan["old"],
                             fail=scenario in ("unexpected", "tampered"))
            if verified:
                self.assertEqual(verified["old"], plan["old"])
                return run("git", "show", verified["head"] + ":manifest-el9-shared.yaml", cwd=work / "fork")

        original = commit("upstream", "manifest-el9-shared.yaml")
        self.assertEqual(maintain("missing", original), "upstream")
        git("switch", "-c", "coreos/c9s")
        commit("PATCH/main", "marker")
        invalid_old = commit("local adjustment", "manifest-el9-shared.yaml")
        env.update(SCENARIO="current", REQUEST=f"{url} main {original} coreos/c9s")
        self.assertEqual(maintain("migrate", original), "local adjustment")
        phase(self.root / "invalid-current", "verify",
              EXPECTED_OLD=invalid_old, fail=True)
        git("reset", "--hard", original)
        (repo / ".okd-fork").write_text(f"coreos/c9s\n{url}\nmain\n")
        git("add", ".okd-fork")
        git("commit", "-qm", "PATCH/main")
        old = commit("local adjustment", "manifest-el9-shared.yaml")
        git("switch", "main")
        self.assertEqual(maintain("current", original), "local adjustment")
        new = commit("unrelated", "input")
        self.assertEqual(maintain("clean", new), "local adjustment")
        for scenario in ("unexpected", "broken", "tampered"):
            maintain(scenario, new)
        conflict = commit("conflicting upstream change", "manifest-el9-shared.yaml")
        self.assertEqual(maintain("conflict", conflict), "resolved")
        self.assertEqual(git("rev-parse", "coreos/c9s"), old)

    def test_rpm_query_fallback(self):
        self.assertIn("%{PAYLOADDIGEST}", repository.QUERY)
        self.assertIn("%{PAYLOADSHA256}", repository.RPM6_QUERY)
        self.fixture("rpm", """
if [[ $* == *PAYLOADDIGEST* ]]; then
    echo 'error: incorrect format: unknown tag: "PAYLOADDIGEST"' >&2
    exit 0
fi
echo 'cri-o 0 1 1.el9 x86_64 header digest'
""")
        with mock.patch.dict(os.environ, {"PATH": f"{self.root}:{os.environ['PATH']}"}):
            query, line = repository.query_rpm(self.root / "x.rpm")
        self.assertEqual(query, repository.RPM6_QUERY)
        self.assertEqual(line, "cri-o 0 1 1.el9 x86_64 header digest")

    def test_image_kernel_replacement(self):
        self.fixture("podman", r"""
if [[ $1 == login ]]; then
    cat >/dev/null
    exit 0
fi
printf '%s\n' "$*" >> "$PODMAN_LOG"
if [[ $1 == push ]]; then
    while [[ $# -gt 0 ]]; do
        if [[ $1 == --digestfile ]]; then
            printf 'sha256:%064d\n' 1 > "$2"
            shift
        fi
        shift
    done
fi
""")
        runner_temp = self.root / "runner-temp"
        runner_temp.mkdir()
        log = self.root / "podman.log"
        env = dict(
            self.env, PATH=f"{self.root}:{os.environ['PATH']}",
            GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1", GITHUB_SHA=REV,
            GITHUB_REPOSITORY="Gentoli/okd-os", GH_TOKEN="token",
            GITHUB_ACTOR="tester", TARGET="4.22-c9s", OKD_VERSION="4.22",
            REGISTRY="ghcr.io/gentoli", PAYLOAD=DIGEST,
            RELEASE_TAG="4.22.0-okd-scos.10", RELEASE_SHA=REV,
            STREAM="c9s", EL="9", BASE=DIGEST, OS_SHA=FORK,
            SOURCE="quay.io/example/base@sha256:" + "d" * 64,
            RUNNER_TEMP=str(runner_temp),
            GITHUB_OUTPUT=str(self.root / "outputs-image"),
            PODMAN_LOG=str(log),
        )

        def build(kind, kernel, composed, strategy):
            log.write_text("")
            run_env = dict(env, STRATEGY=strategy)
            for key, value in (("KERNEL", kernel), ("COMPOSED_KERNEL", composed)):
                if value is None:
                    run_env.pop(key, None)
                else:
                    run_env[key] = value
            run("just", "--justfile", str(ROOT / "justfile"), "image", "build", kind,
                cwd=self.root, env=run_env)
            return next(line for line in log.read_text().splitlines() if line.startswith("build "))

        line = build("node", "5.14.0-775.el9", "5.14.0-775.el9", "compose")
        self.assertIn("REPLACE_KERNEL=false", line)
        self.assertIn("VERSION=5.14.0-775.el9", line)

        line = build("node", "5.14.0-775.el9", "5.14.0-774.el9", "compose")
        self.assertIn("REPLACE_KERNEL=true", line)
        self.assertIn("VERSION=5.14.0-775.el9", line)

        line = build("node", "5.14.0-775.el9", None, "reuse")
        self.assertIn("REPLACE_KERNEL=true", line)
        self.assertIn("VERSION=5.14.0-775.el9", line)

        line = build("node", None, "5.14.0-775.el9", "compose")
        self.assertIn("REPLACE_KERNEL=false", line)
        self.assertIn("VERSION=5.14.0-775.el9", line)

        line = build("toolkit", "5.14.0-775.el9", "5.14.0-775.el9", "compose")
        self.assertIn("-f Dockerfile.dtk", line)
        self.assertIn("VERSION=5.14.0-775.el9", line)
        self.assertNotIn("kernel=", (self.root / "outputs-image").read_text())

    def test_kernel_check(self):
        self.resolve("4.20-c9s")
        jobs_420 = self.render("4.20-c9s")
        self.resolve("4.22-c9s")
        jobs_422 = self.render("4.22-c9s")

        self.assertEqual(set(jobs_420["match"]["needs"]), {"node", "toolkit", "compose"})
        self.assertEqual(jobs_420["match"]["env"]["EXPECTED_KERNEL"],
                         "${{ needs.compose.outputs.kernel }}")
        self.assertEqual(set(jobs_422["match"]["needs"]), {"node", "toolkit", "compose"})
        hydrated_kernel = "6.12.0-295.el9"
        self.assertEqual(jobs_422["match"]["env"]["EXPECTED_KERNEL"], hydrated_kernel)

        self.fixture("podman", r"""
if [[ $1 == login ]]; then
    cat >/dev/null
    exit 0
fi
if [[ $* == *kernel-core* ]]; then
    printf '%s\n' "$NODE_KERNEL"
else
    printf '%s\n' "$TOOLKIT_KERNEL"
fi
""")

        def check(expected, node, toolkit, fail=False):
            env = dict(self.env, PATH=f"{self.root}:{os.environ['PATH']}",
                       GH_TOKEN="token", GITHUB_ACTOR="tester",
                       NODE="node", DTK="toolkit", EXPECTED_KERNEL=expected,
                       NODE_KERNEL=node, TOOLKIT_KERNEL=toolkit)
            run("just", "--justfile", str(ROOT / "justfile"), "check-kernel", "check",
                cwd=self.root, env=env, fail=fail)

        # Preserved 4.20 kernel A comes from the measured compose image.
        a_kernel = "5.14.0-100.el9"
        b_kernel = "5.14.0-200.el9"
        check(a_kernel, a_kernel, a_kernel)
        check(a_kernel, b_kernel, b_kernel, fail=True)
        check(a_kernel, b_kernel, a_kernel, fail=True)
        check("", a_kernel, a_kernel, fail=True)

        # 4.22 hydration selected B over composed A; overlays install B/B.
        check(hydrated_kernel, hydrated_kernel, hydrated_kernel)
        check(hydrated_kernel, a_kernel, a_kernel, fail=True)

    def test_image_compose_containerfile(self):
        self.fixture("podman", r"""
if [[ $1 == login ]]; then
    cat >/dev/null
    exit 0
fi
printf '%s\n' "$*" >> "$PODMAN_LOG"
case "$1" in
    build) ;;
    create) echo container-id ;;
    run)
        if [[ $* == *kernel-core* ]]; then
            echo 5.14.0-775.el9
        elif [[ ${INVENTORY_FAILURE:-} == 1 ]]; then
            head -n1 repo/expected
        else
            cat repo/expected
        fi
        ;;
    cp)
        mkdir -p evidence/image
        cp repo/okd.repo evidence/image/secret.repo
        cp image-evidence/expected evidence/image/expected
        cp image-evidence/history.sqlite evidence/image/history.sqlite
        ;;
    push)
        while [[ $# -gt 0 ]]; do
            if [[ $1 == --digestfile ]]; then
                printf 'sha256:%064d\n' 1 > "$2"
                shift
            fi
            shift
        done
        ;;
esac
""")
        (self.root / "os").mkdir()
        (self.root / "os/Containerfile").write_text(
            "FROM base as build\n"
            "RUN --mount=type=bind,target=/run/src /run/src/build-node-image.sh\n"
            "FROM build as metadata\n"
            "RUN true\n")
        (self.root / "scripts/runtime").mkdir(parents=True)
        shutil.copyfile(ROOT / "scripts/runtime/provenance.py",
                        self.root / "scripts/runtime/provenance.py")
        repo = self.root / "repo"
        repo.mkdir()
        identities = [
            ("cri-o", 0, "1", "1.el9", "x86_64"),
            ("conmon-rs", 0, "2", "2.el9", "x86_64"),
        ]
        expected = [f"{name} {epoch} {version} {release} {arch} header payload"
                    for name, epoch, version, release, arch in identities]
        (repo / "expected").write_text("\n".join(expected) + "\n")
        (repo / "okd.repo").write_text("[okd-local]\n")
        (repo / "query").write_text("%{NAME}\n")
        image = self.root / "image-evidence"
        image.mkdir()
        (image / "expected").write_text("\n".join(expected) + "\n")

        def write_history(records):
            history = image / "history.sqlite"
            history.unlink(missing_ok=True)
            db = sqlite3.connect(history)
            db.executescript("""
                CREATE TABLE trans(id, state);
                CREATE TABLE trans_item(id, trans_id, item_id, repo_id, action);
                CREATE TABLE repo(id, repoid);
                CREATE TABLE rpm(item_id, name, epoch, version, release, arch);
                INSERT INTO trans VALUES(1, 1);
                INSERT INTO repo VALUES(1, 'okd-rpm-build');
            """)
            for index, (name, epoch, version, release, arch) in enumerate(records, 1):
                db.execute("INSERT INTO rpm VALUES(?, ?, ?, ?, ?, ?)",
                           (index, name, epoch, version, release, arch))
                db.execute("INSERT INTO trans_item VALUES(?, 1, ?, 1, 1)",
                           (index, index))
            db.commit()
            db.close()

        write_history(identities)
        runner_temp = self.root / "runner-temp"
        runner_temp.mkdir()
        log = self.root / "podman.log"
        env = dict(
            self.env, PATH=f"{self.root}:{os.environ['PATH']}",
            GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1", GITHUB_SHA=REV,
            GITHUB_REPOSITORY="Gentoli/okd-os", GH_TOKEN="token",
            GITHUB_ACTOR="tester", TARGET="4.22-c9s", OKD_VERSION="4.22",
            REGISTRY="ghcr.io/gentoli", PAYLOAD=DIGEST,
            RELEASE_TAG="4.22.0-okd-scos.10", RELEASE_SHA=REV,
            STREAM="c9s", EL="9", STRATEGY="compose",
            BASE=DIGEST, OS_SHA=FORK, RUNNER_TEMP=str(runner_temp),
            GITHUB_OUTPUT=str(self.root / "outputs-image"),
            PODMAN_LOG=str(log),
        )
        run("just", "--justfile", str(ROOT / "justfile"), "image", "build", "compose",
            cwd=self.root, env=env)
        line = next(line for line in log.read_text().splitlines() if line.startswith("build "))
        containerfile = runner_temp / "os.Containerfile"
        self.assertIn(f"-f {containerfile}", line)
        generated = containerfile.read_text()
        self.assertLess(generated.index("L /opt/cni"), generated.index("FROM build as metadata"))
        self.assertFalse((self.root / "evidence/checksums").exists())
        self.assertEqual((self.root / "evidence/expected").read_text(),
                         (repo / "expected").read_text())
        output = (self.root / "outputs-image").read_text()
        self.assertIn("image=ghcr.io/gentoli/stream-coreos@sha256:", output)
        self.assertIn("kernel=5.14.0-775.el9", output)

        (image / "expected").write_text(expected[0] + "\n")
        write_history(identities[:1])
        shutil.rmtree(self.root / "evidence")
        log.write_text("")
        result = subprocess.run(
            ["just", "--justfile", str(ROOT / "justfile"), "image", "build", "compose"],
            cwd=self.root, env={**os.environ, **env}, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("conmon-rs", result.stderr + result.stdout)
        evidence = self.root / "evidence"
        self.assertTrue((evidence / "compose.log").is_file())
        self.assertEqual((evidence / "installed").read_text(),
                         "\n".join(expected) + "\n")
        self.assertEqual((evidence / "image/expected").read_text(), expected[0] + "\n")

        # A failed installed-inventory comparison also preserves partial evidence.
        (image / "expected").write_text("\n".join(expected) + "\n")
        write_history(identities)
        shutil.rmtree(evidence)
        log.write_text("")
        result = subprocess.run(
            ["just", "--justfile", str(ROOT / "justfile"), "image", "build", "compose"],
            cwd=self.root, env={**os.environ, **env, "INVENTORY_FAILURE": "1"},
            capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("conmon-rs", result.stderr + result.stdout)
        self.assertTrue((evidence / "compose.log").is_file())
        self.assertEqual((evidence / "expected").read_text(),
                         "\n".join(expected) + "\n")
        self.assertEqual((evidence / "installed").read_text(), expected[0] + "\n")
        self.assertFalse((evidence / "image").exists())

    def test_transaction_origin(self):
        (self.root / "expected").write_text("cri-o 0 1 1.el9 x86_64 header payload\n")
        db = sqlite3.connect(self.root / "history.sqlite")
        db.executescript("""
            CREATE TABLE trans(id, state);
            CREATE TABLE trans_item(id, trans_id, item_id, repo_id, action);
            CREATE TABLE repo(id, repoid);
            CREATE TABLE rpm(item_id, name, epoch, version, release, arch);
            INSERT INTO trans VALUES(1, 1), (2, 1);
            INSERT INTO repo VALUES(1, 'okd-rpm-build'), (2, 'c9s-sig-cloud-okd');
            INSERT INTO rpm VALUES(1, 'cri-o', 0, '1', '1.el9', 'x86_64');
            INSERT INTO trans_item VALUES(1, 1, 1, 1, 1);
        """)
        run("python3", "scripts/runtime/provenance.py",
            self.root / "expected", self.root)
        db.execute("INSERT INTO trans_item VALUES(2, 2, 1, 2, 9)")
        db.commit()
        db.close()
        run("python3", "scripts/runtime/provenance.py",
            self.root / "expected", self.root, fail=True)

    def test_rendered_history(self):
        # Use a throwaway Git directory to exercise orphan and fast-forward publication.
        run("git", "init", "-q", cwd=self.root)
        run("git", "config", "user.name", "Test", cwd=self.root)
        run("git", "config", "user.email", "test@example.org", cwd=self.root)
        shutil.copytree(ROOT / "scripts", self.root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(ROOT / "justfile", self.root / "justfile")
        for path in ["Dockerfile", "Dockerfile.dtk"]:
            shutil.copyfile(ROOT / path, self.root / path)
        (self.root / ".gitignore").write_text("__pycache__/\n")
        run("git", "add", ".gitignore", "Dockerfile", "Dockerfile.dtk", "justfile", "scripts", cwd=self.root)
        run("git", "commit", "-qm", "Source", cwd=self.root)
        source = run("git", "rev-parse", "HEAD", cwd=self.root)
        (self.root / "out").mkdir()
        workflow = self.root / "out/build.yaml"
        env = dict(self.env, TARGET="4.22-c9s", GITHUB_SHA=source)
        workflow.write_text("one")
        first = run("just", "stage", "run", cwd=self.root, env=env)
        self.assertIn(f"Hydrate 4.22-c9s from {source}",
                      run("git", "log", "-1", "--format=%B", first, cwd=self.root))
        files = run("git", "ls-tree", "-r", "--name-only", first, cwd=self.root).splitlines()
        for name in ("justfile", "scripts/runtime/provider.just", "scripts/runtime/sig.just"):
            self.assertIn(name, files)
        self.assertFalse(any(path.startswith("scripts/just/") for path in files))
        self.assertFalse(any(path.endswith(".patch") for path in files))
        for name in ("dispatch", "kernel", "render", "scos-base", "stage"):
            self.assertNotIn(f"scripts/{name}.just", files)
        self.assertFalse(any(path.endswith(".sh") for path in files))
        self.assertEqual(first, run("just", "stage", "run", first, cwd=self.root, env=env))
        staged = self.root / "staged"
        staged.mkdir()
        archive = subprocess.Popen(["git", "-C", str(self.root), "archive", first],
                                   stdout=subprocess.PIPE)
        subprocess.run(["tar", "-x", "-C", str(staged)], stdin=archive.stdout, check=True)
        archive.stdout.close()
        self.assertEqual(archive.wait(), 0)
        modules = {line.split()[0] for line in run("just", "--list", cwd=staged).splitlines() if line.strip()}
        for name in ("check-kernel", "image", "install", "kola", "promote", "provider", "sig"):
            self.assertIn(name, modules)
        for name in ("dispatch", "kernel", "render", "scos-base", "stage"):
            self.assertNotIn(name, modules)
        workflow.write_text("two")
        second = run("just", "stage", "run", first, cwd=self.root, env=env)
        self.assertEqual(run("git", "rev-parse", f"{second}^", cwd=self.root), first)
        self.assertEqual(run("git", "show", f"{second}:.github/workflows/build.yaml", cwd=self.root), "two")

        # A prompt-only commit and a stray cache file preserve the staged tree.
        (self.root / ".github/prompts").mkdir(parents=True, exist_ok=True)
        (self.root / ".github/prompts/review.md").write_text("prompt\n")
        run("git", "add", ".github/prompts/review.md", cwd=self.root)
        run("git", "commit", "-qm", "Prompt only", cwd=self.root)
        prompt_sha = run("git", "rev-parse", "HEAD", cwd=self.root)
        prompt_env = {**env, "GITHUB_SHA": prompt_sha}
        self.assertEqual(run("just", "stage", "run", second, cwd=self.root, env=prompt_env), second)
        prompted = run("just", "stage", "run", cwd=self.root, env=prompt_env)
        self.assertEqual(run("git", "rev-parse", f"{prompted}^{{tree}}", cwd=self.root),
                         run("git", "rev-parse", f"{second}^{{tree}}", cwd=self.root))
        self.assertIn(f"Hydrate 4.22-c9s from {prompt_sha}",
                      run("git", "log", "-1", "--format=%B", prompted, cwd=self.root))
        cache = self.root / "scripts/runtime/__pycache__/provider.cpython-312.pyc"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(b"cache")
        self.assertEqual(run("just", "stage", "run", second, cwd=self.root, env=prompt_env), second)
        files = run("git", "ls-tree", "-r", "--name-only", second, cwd=self.root).splitlines()
        self.assertFalse(any(path.endswith(".pyc") for path in files))

        # A tracked runtime edit changes the staged tree.
        provider = self.root / "scripts/runtime/provider.just"
        original_provider = provider.read_text()
        provider.write_text(original_provider + "\n# tracked runtime edit\n")
        run("git", "add", "scripts/runtime/provider.just", cwd=self.root)
        run("git", "commit", "-qm", "Runtime edit", cwd=self.root)
        runtime_sha = run("git", "rev-parse", "HEAD", cwd=self.root)
        runtime_env = {**env, "GITHUB_SHA": runtime_sha}
        changed = run("just", "stage", "run", second, cwd=self.root, env=runtime_env)
        self.assertNotEqual(changed, second)
        self.assertNotEqual(
            run("git", "rev-parse", f"{changed}^{{tree}}", cwd=self.root),
            run("git", "rev-parse", f"{second}^{{tree}}", cwd=self.root))
        self.assertIn("# tracked runtime edit",
                      run("git", "show", f"{changed}:scripts/runtime/provider.just", cwd=self.root))
        provider.write_text(original_provider)

        # Exercise the complete publish path against a local bare remote. Only
        # the GitHub API is simulated; dispatch is a plain branch push.
        self.fixture("gh", """case "$1" in
    auth) exit 0 ;;
    api) echo "$GITHUB_SHA" ;;
    *) exit 1 ;;
esac""")
        env.update(PATH=f"{self.root}:{os.environ['PATH']}", GIT_ALLOW_PROTOCOL="file",
                   BUILD_MODE="release", FORCE="true", RUNNER_TEMP=str(self.root),
                   GITHUB_SERVER_URL="https://github.com", GITHUB_REF_NAME="main",
                   GITHUB_STEP_SUMMARY=str(self.root / "summary"))
        run("git", "init", "--bare", "-q", "remote", cwd=self.root)
        run("git", "remote", "add", "origin", str(self.root / "remote"), cwd=self.root)
        for content in ("first", "second", "second"):
            workflow.write_text(content)
            run("just", "dispatch", "run", cwd=self.root, env=env)
        remote = self.root / "remote"
        tip = run("git", "rev-parse", "refs/heads/rendered/4.22-c9s", cwd=remote)
        self.assertEqual(run("git", "rev-list", "--count", tip, cwd=remote), "3")
        parent = run("git", "rev-parse", f"{tip}^", cwd=remote)
        self.assertEqual(run("git", "rev-parse", f"{tip}^{{tree}}", cwd=remote),
                         run("git", "rev-parse", f"{parent}^{{tree}}", cwd=remote))
        self.assertEqual(run("git", "tag", "--list", cwd=remote), "")
        self.assertIn("Pushed rendered/4.22-c9s", (self.root / "summary").read_text())


class LiveMirror(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("OKD_MIRROR_INTEGRATION") == "1",
                         "Set OKD_MIRROR_INTEGRATION=1 to check the fork mirror")
    def test_live_mirror_preserves_recorded_revisions(self):
        mirror = os.environ.get("OKD_MIRROR_URL", MIRROR_URL)
        patterns = []
        for target, sha in sorted(EXPECTED_REVISIONS.items()):
            patterns.extend((f"refs/tags/source/{target}/{sha}", f"refs/heads/{target}"))
        refs = {}
        for line in run("git", "ls-remote", mirror, *patterns).splitlines():
            sha, ref = line.split("\t", 1)
            refs[ref] = sha
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            run("git", "init", "-q", cwd=work)
            run("git", "remote", "add", "origin", mirror, cwd=work)
            for target, sha in sorted(EXPECTED_REVISIONS.items()):
                tag = f"refs/tags/source/{target}/{sha}"
                branch = f"refs/heads/{target}"
                if tag in refs:
                    self.assertEqual(refs[tag], sha, tag)
                    ref = tag
                else:
                    self.assertEqual(refs.get(branch), sha, f"{target} {sha} is not preserved")
                    ref = branch
                run("git", "fetch", "--no-tags", "-q", "origin", ref, cwd=work)
                self.assertEqual(run("git", "rev-parse", "FETCH_HEAD^{commit}", cwd=work), sha)
            for version in ("4.20", "4.22"):
                with self.subTest(target=f"okd/os-{version}"):
                    target = f"okd/os-{version}"
                    source = work / f"os-{version}"
                    source.mkdir()
                    for name in ("c9s.repo", "packages-openshift.yaml", "build-node-image.sh"):
                        data = run("git", "show", f"{EXPECTED_REVISIONS[target]}:{name}", cwd=work)
                        (source / name).write_text(data + "\n")
                    script = (source / "build-node-image.sh").read_text()
                    self.assertNotIn("includepkgs", script)
                    self.assertIn("test -s /etc/yum.repos.d/secret.repo", script)
                    run("bash", "-n", str(source / "build-node-image.sh"))
                    self.assertEqual((source / "packages-openshift.yaml").read_text().count(
                        "test -s /var/lib/dnf/history.sqlite"), 1)
                    cfg = repository.policy(repository.SIG, source)
                    self.assertNotIn("c9s-sig-cloud-okd", cfg)
                    for section in cfg.sections():
                        field = "includepkgs" if section == "okd-rpm-build" else "excludepkgs"
                        self.assertEqual(set(cfg[section][field].split(",")), repository.SIG)
                    target = f"rpms/oc-{version}"
                    spec = run("git", "show", f"{EXPECTED_REVISIONS[target]}:oc.spec", cwd=work)
                    self.assertNotIn("BuildRequires:  goversioninfo", spec)
            provider = run(
                "git", "show",
                f"{EXPECTED_REVISIONS['rpms/crio-credential-provider-4.22']}:crio-credential-provider.spec",
                cwd=work)
            self.assertIn("Provides: ose-crio-credential-provider", provider)


class ForkPublish(unittest.TestCase):
    TARGET = "rpms/oc-4.22"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.remote = self.root / "remote.git"
        self.work = self.root / "work"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text("#!/usr/bin/env bash\n[[ $1 == auth && $2 == setup-git ]]\n")
        gh.chmod(0o755)
        self.script = self.publish_script()
        run("git", "init", "--bare", "-q", str(self.remote))
        run("git", "init", "-q", "-b", "main", str(self.work))
        run("git", "remote", "add", "origin", str(self.remote), cwd=self.work)
        self.old = self.commit("old")
        run("git", "push", "-q", "origin", f"HEAD:refs/heads/{self.TARGET}", cwd=self.work)

    @staticmethod
    def publish_script():
        document = yaml.safe_load((ROOT / ".github/workflows/sync-fork.yaml").read_text())
        for job in document["jobs"].values():
            for step in job.get("steps", []):
                if step.get("id") == "publish":
                    return step["run"]
        raise AssertionError("Publish step not found")

    def git(self, *args, cwd=None):
        return run("git", *args, cwd=cwd or self.work)

    def commit(self, name, message=None):
        (self.work / "payload").write_text(name)
        self.git("add", "payload")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                 "commit", "-qm", message or name)
        return self.git("rev-parse", "HEAD")

    def publish(self, old, head, signed="", outcome="failure", target=None):
        target = target or self.TARGET
        output = self.root / "github-output"
        output.write_text("")
        env = dict(
            HOME=str(self.root),
            PATH=f"{self.bin}:{os.environ['PATH']}",
            GH_TOKEN="test-token",
            OLD=old,
            HEAD_SHA=head,
            TARGET=target,
            STAGE=f"staging/1-1/{target}",
            SIGNED=signed,
            SIGN_OUTCOME=outcome,
            GITHUB_OUTPUT=str(output),
            GIT_ALLOW_PROTOCOL="file",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
        )
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", self.script],
            cwd=self.work, env=env, capture_output=True, text=True)
        return result, output.read_text()

    def remote_rev(self, ref):
        result = subprocess.run(["git", "rev-parse", "--verify", ref],
                                cwd=self.remote, capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None

    def unreachable_commit(self):
        self.git("checkout", "-q", "--orphan", "other")
        other = self.commit("other")
        self.git("checkout", "-q", "main")
        self.git("push", "-q", "origin", "other:refs/heads/unused")
        return other

    def test_untagged_old_tip_is_preserved_in_same_push(self):
        new = self.commit("new")
        result, output = self.publish(self.old, new)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"sha={new}", output)
        self.assertEqual(self.remote_rev(f"refs/heads/{self.TARGET}"), new)
        self.assertEqual(self.remote_rev(f"refs/tags/source/{self.TARGET}/{new}"), new)
        self.assertEqual(self.remote_rev(f"refs/tags/source/{self.TARGET}/{self.old}"), self.old)

    def test_existing_matching_old_tag_is_accepted(self):
        new = self.commit("new")
        old_tag = f"refs/tags/source/{self.TARGET}/{self.old}"
        self.git("update-ref", old_tag, self.old, cwd=self.remote)
        result, output = self.publish(self.old, new)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"sha={new}", output)
        self.assertEqual(self.remote_rev(f"refs/heads/{self.TARGET}"), new)
        self.assertEqual(self.remote_rev(old_tag), self.old)

    def test_current_fork_reuses_existing_tag(self):
        tag = f"refs/tags/source/{self.TARGET}/{self.old}"
        self.git("push", "-q", "origin", f"HEAD:{tag}")
        result, output = self.publish(self.old, self.old)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"sha={self.old}", output)
        self.assertEqual(self.remote_rev(f"refs/heads/{self.TARGET}"), self.old)
        self.assertEqual(self.remote_rev(tag), self.old)

    def test_initial_publish_skips_old_tag(self):
        target = "rpms/oc-4.20"
        new = self.commit("new")
        result, output = self.publish("", new, target=target)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"sha={new}", output)
        self.assertEqual(self.remote_rev(f"refs/heads/{target}"), new)
        self.assertEqual(self.remote_rev(f"refs/tags/source/{target}/{new}"), new)

    def test_signed_publish_preserves_old_tip(self):
        new = self.commit("new")
        self.git("push", "-q", "origin", f"HEAD:refs/heads/staging/1-1/{self.TARGET}")
        result, output = self.publish(self.old, new, signed=new, outcome="success")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"sha={new}", output)
        self.assertEqual(self.remote_rev(f"refs/heads/{self.TARGET}"), new)
        self.assertEqual(self.remote_rev(f"refs/tags/source/{self.TARGET}/{new}"), new)
        self.assertEqual(self.remote_rev(f"refs/tags/source/{self.TARGET}/{self.old}"), self.old)

    def test_conflicting_old_tag_aborts_entire_update(self):
        new = self.commit("new")
        other = self.unreachable_commit()
        conflict = f"refs/tags/source/{self.TARGET}/{self.old}"
        self.git("update-ref", conflict, other, cwd=self.remote)
        result, output = self.publish(self.old, new)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("sha=", output)
        self.assertEqual(self.remote_rev(f"refs/heads/{self.TARGET}"), self.old)
        self.assertIsNone(self.remote_rev(f"refs/tags/source/{self.TARGET}/{new}"))
        self.assertEqual(self.remote_rev(conflict), other)

    def test_conflicting_new_tag_aborts_entire_update(self):
        new = self.commit("new")
        other = self.unreachable_commit()
        conflict = f"refs/tags/source/{self.TARGET}/{new}"
        self.git("update-ref", conflict, other, cwd=self.remote)
        result, output = self.publish(self.old, new)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("sha=", output)
        self.assertEqual(self.remote_rev(f"refs/heads/{self.TARGET}"), self.old)
        self.assertIsNone(self.remote_rev(f"refs/tags/source/{self.TARGET}/{self.old}"))
        self.assertEqual(self.remote_rev(conflict), other)


if __name__ == "__main__":
    unittest.main(verbosity=2)
