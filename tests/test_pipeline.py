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

ROOT = Path(__file__).resolve().parents[1]
REV = "a" * 40
FORK = "b" * 40
DIGEST = "quay.io/okd/scos-content@sha256:" + "c" * 64
spec = importlib.util.spec_from_file_location("repository", ROOT / "scripts/repository.py")
repository = importlib.util.module_from_spec(spec)
spec.loader.exec_module(repository)


def run(*args, cwd=ROOT, env=None, fail=False):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                            env={**os.environ, **(env or {})})
    if bool(result.returncode) != fail:
        raise AssertionError(f"{args} returned {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout.strip()


def assignments(text):
    return dict(line.split("=", 1) for line in text.splitlines())


class Pipeline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(GITHUB_REPOSITORY="Gentoli/okd-os", GITHUB_SHA=REV,
                        RENDER_DIR=str(self.root), VM=DIGEST, BASE=DIGEST, COSA=DIGEST,
                        OS_SHA=FORK, CRI_O_SHA=FORK, CRI_TOOLS_SHA=FORK,
                        OC_SHA=FORK, CRIO_CREDENTIAL_PROVIDER_SHA=FORK)
        self.workflow = self.root / ".github/workflows/build.yaml"
        self.workflow.parent.mkdir(parents=True)

    def fixture(self, name, script):
        file = self.root / name
        file.write_text("#!/usr/bin/env bash\nset -eu\n" + script)
        file.chmod(0o755)

    def resolve(self, target, mode="release", stream="c10s", fail=False):
        version = target.split("-")[0]
        (self.root / "outputs").write_text("")
        self.fixture("gh", """if [[ $2 == */commits/* ]]; then echo "$GITHUB_SHA"; else
echo '[{"draft":false,"prerelease":false,"tag_name":"%s.0-okd-scos.10","body":"Pull From: %s"}]'
fi""" % (version, DIGEST.replace("scos-content", "scos-release")))
        self.fixture("oc", """echo '{"references":{"spec":{"tags":[{"name":"stream-coreos","from":{"name":"%s"}}]}}}'""" % DIGEST)
        self.fixture("skopeo", """[[ $STREAM_FIXTURE != error ]] || exit 1
if [[ $* == *centos/centos* ]]; then printf 'sha256:%064d\\n' 1; exit 0; fi
echo "{\\"Labels\\":{\\"com.coreos.stream\\":\\"$STREAM_FIXTURE\\"}}" """)
        self.fixture("podman", 'echo "6.12.0-295.el$TEST_EL"')
        self.fixture("git", """[[ $1 == ls-remote ]]
if [[ $* == *c9s-sig-cloud-okd-4.22 ]]; then exit 2; fi
echo "$GITHUB_SHA" """)
        env = dict(self.env, PATH=f"{self.root}:{os.environ['PATH']}", BUILD_MODE=mode,
                   GITHUB_OUTPUT=str(self.root / "outputs"), TEST_EL=target.split("-c")[1][:-1],
                   STREAM_FIXTURE=stream)
        run("kotlinr", "pipeline/resolve.main.kts", target, env=env, fail=fail)
        if not fail:
            outputs = assignments((self.root / "outputs").read_text())
            self.env["PINS"] = outputs["pins"]
            for sync in json.loads(outputs["syncs"])["include"]:
                name = sync["name"]
                outputs[name] = sync["request"]
                outputs[f"{name}_rule"] = sync["rule"]
                outputs[f"{name}_lock"] = sync["lock"]
                outputs[f"{name}_result"] = sync["result"]
            return outputs

    def render(self, target):
        run("kotlinr", "pipeline/build.main.kts", target, env=self.env)
        run("actionlint", self.workflow)
        return yaml.safe_load(self.workflow.read_text())["jobs"]

    def check_recipes(self, jobs, version):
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
            self.assertEqual(source["repository"], "gentoli/okd-os-mirrors")
            self.assertEqual(source["ref"], FORK if maintained else REV)
            self.assertEqual(source["ref"], job["env"]["SOURCE_SHA"])
            if maintained:
                self.assertEqual(job["env"]["SOURCE_BASE"], REV)
            commands = "\n".join(s.get("run", "") for s in job["steps"])
            self.assertIn("dnf builddep -y source/" + spec, commands)
            self.assertIn(command, commands)
            self.assertEqual("goversioninfo" in commands, name == "oc")
            self.assertNotIn(" apply ", commands)
            if name not in {"kubernetes", "oc"}:
                self.assertTrue(any(s.get("uses", "").startswith("extractions/setup-just@")
                                    for s in job["steps"]))
            for step in job["steps"]:
                if "run" in step:
                    run("bash", "-n", "-c", step["run"])
        self.assertEqual(jobs["rpm-oc"]["env"]["RPM_VERSION"], version + ".0")
        for name in ("cri-o", "cri-tools", "conmon-rs"):
            job = jobs["rpm-" + name]
            self.assertEqual(job["env"]["SPEC"], f"SPECS/{name}.spec")
            self.assertIn("just sig build", [step.get("run") for step in job["steps"]])
            self.assertTrue(any(s.get("uses", "").startswith("extractions/setup-just@")
                                for s in job["steps"]))

    def test_target_graphs(self):
        for target, count in [("4.22-c9s", 9), ("4.20-c9s", 8), ("4.22-c10s", 0)]:
            with self.subTest(target=target):
                outputs = self.resolve(target)
                if target == "4.22-c9s":
                    for package, key in (("cri-o", "crio"), ("cri-tools", "tools")):
                        rule = json.loads(outputs[f"{key}_rule"])
                        self.assertEqual(rule["kind"], "sig-rpm")
                        self.assertEqual(rule["references"], {
                            "c9s": f"upstream/CentOS/cloud/rpms/{package}/c9s-sig-cloud-okd-4.20",
                            "c10s": f"upstream/CentOS/cloud/rpms/{package}/c10s-sig-cloud-okd-4.20"})
                        self.assertIn(f"SPECS/{package}.spec", rule["paths"])
                        self.assertEqual(outputs[f"{key}_lock"], f"{key}-4.22-c9s")
                        self.assertEqual(outputs[f"{key}_result"], f"4.22-c9s-{key}")
                jobs = self.render(target)
                if target == "4.22-c9s":
                    document = yaml.safe_load(self.workflow.read_text())
                    triggers = document.get("on", document.get(True))
                    self.assertIn("push", triggers)
                    self.assertEqual(triggers["push"]["branches"], ["rendered/**"])
                    self.assertNotIn("workflow_dispatch", triggers)
                    self.assertEqual(document["concurrency"]["group"], f"build-{target}")
                    self.assertIs(document["concurrency"]["cancel-in-progress"], False)
                rpm = {job for job in jobs if job.startswith("rpm-")}
                self.assertEqual(len(rpm), count)
                self.assertEqual(set(jobs["promote"]["needs"]), {"node", "toolkit", "kola", "match"})
                self.assertEqual(jobs["kola"]["needs"], ["node"])
                if count:
                    version = target.split("-")[0]
                    self.check_recipes(jobs, version)
                    for job_id in ("install", "node", "toolkit", "match", "promote", "kola"):
                        self.assertTrue(any(s.get("uses", "").startswith("extractions/setup-just@")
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
                        self.assertEqual(os_checkout["ref"], FORK)
                    kola_commands = [s["run"] for s in jobs["kola"]["steps"] if "run" in s]
                    self.assertIn("just kola setup-host", kola_commands)
                    self.assertIn("just kola setup-workdir", kola_commands)
                    self.assertIn("just kola login", kola_commands)
                    self.assertIn("just kola fetch-oci okd", kola_commands)
                    self.assertIn("just kola fetch-oci upstream", kola_commands)
                    self.assertIn("just kola fetch-vm", kola_commands)
                    self.assertIn("just kola run okd", kola_commands)
                    self.assertIn(
                        "just kola run upstream || echo '::warning::Kola tests failed for the "
                        "upstream comparison image.'", kola_commands)
                    self.assertEqual(outputs["oc"], f"https://github.com/openshift/oc.git release-{version} {REV} rpms/oc-{version}")
                    self.assertEqual("provider" in outputs, count == 9)
                    self.assertIn("os", outputs)
                    self.assertEqual(set(jobs["repository"]["needs"]), rpm)
                    self.assertEqual(jobs["install"]["needs"], ["repository"])
                    self.assertEqual(jobs["compose"]["needs"], ["install"])
                    for job in ("node", "toolkit"):
                        self.assertEqual(jobs[job]["needs"], ["compose"])
                    if count == 9:
                        self.assertIn("crio", outputs)
                        self.assertEqual(jobs["rpm-cri-o"]["env"]["SOURCE_SHA"], FORK)
                        self.assertEqual(jobs["rpm-conmon-rs"]["env"]["SOURCE_SHA"], REV)
                        first = self.workflow.read_bytes()
                        self.render(target)
                        self.assertEqual(first, self.workflow.read_bytes())
                        for key in ("OS_SHA", "OC_SHA", "CRIO_CREDENTIAL_PROVIDER_SHA"):
                            run("kotlinr", "pipeline/build.main.kts", target, env={**self.env, key: ""}, fail=True)
                else:
                    self.assertNotIn("os", outputs)
                    self.assertNotIn("oc", outputs)
                    self.assertNotIn("provider", outputs)
                    self.assertNotIn("crio", outputs)
                    self.assertNotIn("compose", jobs)
                    self.assertNotIn("repository", jobs)

    def test_skip_and_lookup_failure(self):
        self.assertEqual(self.resolve("4.22-c10s", stream="c9s")["strategy"], "skip")
        self.resolve("4.22-c9s", stream="error", fail=True)

    def test_just_formatting(self):
        for path in [ROOT / "justfile", *sorted((ROOT / "scripts/just").glob("*.just"))]:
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

    def test_manual_rpm(self):
        outputs = self.resolve("4.22-c10s", mode="rpms")
        self.assertIn("rpms/oc-4.22", outputs["oc"])
        self.assertIn("rpms/crio-credential-provider-4.22", outputs["provider"])
        oc_rule = json.loads(outputs["oc_rule"])
        self.assertEqual(oc_rule["target"], "rpms/oc-4.22")
        self.assertEqual(oc_rule["kind"], "openshift-rpm")
        self.assertEqual(oc_rule["paths"], ["oc.spec"])
        self.assertEqual(oc_rule["url"], "https://github.com/Gentoli/okd-os-mirrors.git")
        self.assertEqual(oc_rule["branch"], "upstream/openshift/oc/release-4.22")
        self.assertEqual(oc_rule["upstreamUrl"], "https://github.com/openshift/oc.git")
        self.assertEqual(outputs["oc_result"], "4.22-c10s-oc")
        provider_rule = json.loads(outputs["provider_rule"])
        self.assertEqual(provider_rule["paths"], ["crio-credential-provider.spec"])
        jobs = self.render("4.22-c10s")
        self.check_recipes(jobs, "4.22")
        self.assertIn("install", jobs)
        self.assertNotIn("promote", jobs)

    def fork_ref(self, name):
        return name if run("git", "branch", "--list", name) else f"origin/{name}"

    def test_rpm_forks(self):
        for version in ("4.20", "4.22"):
            ref = self.fork_ref(f"rpms/oc-{version}")
            self.assertNotIn("BuildRequires:  goversioninfo", run("git", "show", f"{ref}:oc.spec"))
        ref = self.fork_ref("rpms/crio-credential-provider-4.22")
        self.assertIn("Provides: ose-crio-credential-provider",
                      run("git", "show", f"{ref}:crio-credential-provider.spec"))

    def test_os_and_repository_policy(self):
        for version in ("4.20", "4.22"):
            ref = self.fork_ref(f"okd/os-{version}")
            for name in ("packages-openshift.yaml", "c9s.repo", "build-node-image.sh"):
                data = run("git", "show", f"{ref}:{name}")
                (self.root / name).write_text(data + "\n")
            script = self.root / "build-node-image.sh"
            self.assertNotIn("includepkgs", script.read_text())
            self.assertIn("test -s /etc/yum.repos.d/secret.repo", script.read_text())
            run("bash", "-n", script)
            cfg = repository.policy(repository.SIG, self.root)
            local = "okd-rpm-build"
            self.assertNotIn("c9s-sig-cloud-okd", cfg)
            self.assertEqual((self.root / "packages-openshift.yaml").read_text().count("test -s /var/lib/dnf/history.sqlite"), 1)
            for section in cfg.sections():
                field = "includepkgs" if section == local else "excludepkgs"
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
        else
            cat repo/expected
        fi
        ;;
    cp)
        mkdir -p evidence
        cp repo/okd.repo evidence/secret.repo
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
        (self.root / "scripts").mkdir()
        (self.root / "scripts/provenance.py").write_text("pass\n")
        repo = self.root / "repo"
        repo.mkdir()
        (repo / "expected").write_text("cri-o 0 1 1.el9 x86_64 header payload\n")
        (repo / "okd.repo").write_text("[okd-local]\n")
        (repo / "query").write_text("%{NAME}\n")
        run("bash", "-c", "sha256sum expected okd.repo query > checksums", cwd=repo)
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
        output = (self.root / "outputs-image").read_text()
        self.assertIn("image=ghcr.io/gentoli/stream-coreos@sha256:", output)
        self.assertIn("kernel=5.14.0-775.el9", output)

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
        run("python3", "scripts/provenance.py", self.root)
        db.execute("INSERT INTO trans_item VALUES(2, 2, 1, 2, 9)")
        db.commit()
        db.close()
        run("python3", "scripts/provenance.py", self.root, fail=True)

    def test_rendered_history(self):
        # Use a throwaway Git directory to exercise orphan and fast-forward publication.
        run("git", "init", "-q", cwd=self.root)
        shutil.copytree(ROOT / "scripts", self.root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(ROOT / "justfile", self.root / "justfile")
        for path in ["Dockerfile", "Dockerfile.dtk"]:
            shutil.copyfile(ROOT / path, self.root / path)
        (self.root / "out").mkdir()
        workflow = self.root / "out/build.yaml"
        env = dict(self.env, TARGET="4.22-c9s")
        workflow.write_text("one")
        first = run("just", "stage", "run", cwd=self.root, env=env)
        files = run("git", "ls-tree", "-r", "--name-only", first, cwd=self.root).splitlines()
        for name in ("justfile", "scripts/just/provider.just", "scripts/just/sig.just"):
            self.assertIn(name, files)
        self.assertFalse(any(path.endswith(".patch") for path in files))
        for name in ("dispatch", "kernel", "render", "stage"):
            self.assertNotIn(f"scripts/just/{name}.just", files)
        self.assertFalse(any(path.endswith(".sh") for path in files))
        self.assertEqual(first, run("just", "stage", "run", first, cwd=self.root, env=env))
        workflow.write_text("two")
        second = run("just", "stage", "run", first, cwd=self.root, env=env)
        self.assertEqual(run("git", "rev-parse", f"{second}^", cwd=self.root), first)
        self.assertEqual(run("git", "show", f"{second}:.github/workflows/build.yaml", cwd=self.root), "two")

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
