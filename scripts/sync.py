# /// script
# requires-python = ">=3.10"
# dependencies = ["PyYAML==6.0.4"]
# ///
"""Prepare a fork, run Copilot, then check its proposed commits on a separate runner."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from runtime.repository import policy, SIG

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(os.environ["RUNNER_TEMP"])
WORK = TMP / "fork"
RESULT = TMP / "proposal"
URL, BRANCH, BASE, TARGET = os.environ["REQUEST"].split()
MARKER = f"PATCH/{BRANCH}"
IDENTITY = f"{TARGET}\n{URL}\n{BRANCH}"
KINDS = {"coreos", "os", "openshift-rpm", "sig-rpm"}
COREOS = {
    "target": "coreos/c9s",
    "kind": "coreos",
    "url": "https://github.com/Gentoli/okd-os-mirrors.git",
    "branch": "upstream/coreos/rhel-coreos-config/main",
    "upstreamUrl": "https://github.com/coreos/rhel-coreos-config.git",
    "upstreamBranch": "main",
    "paths": ["manifest-el9-shared.yaml", "manifest-c9s.yaml", "c9s.repo", "build-args-c9s.conf"],
    "references": {},
}


def require(ok, reason):
    if not ok:
        sys.exit(reason)


def recipe():
    require(re.fullmatch("[0-9a-f]{40}", BASE), "Invalid source revision")
    raw = os.environ.get("RULE", "")
    if raw:
        try:
            rule = json.loads(raw)
        except json.JSONDecodeError:
            require(False, "Invalid fork rule")
    else:
        require(TARGET == COREOS["target"], "Unexpected fork target")
        rule = COREOS
    require(isinstance(rule, dict) and rule.get("target") == TARGET, "Unexpected fork target")
    require(rule.get("kind") in KINDS, "Invalid fork kind")
    require((rule.get("upstreamUrl"), rule.get("upstreamBranch")) == (URL, BRANCH),
            "Unexpected upstream for fork")
    require(isinstance(rule.get("url"), str) and isinstance(rule.get("branch"), str), "Invalid mirror")
    require(isinstance(rule.get("paths"), list) and all(isinstance(p, str) for p in rule["paths"]),
            "Invalid fork paths")
    require(isinstance(rule.get("references", {}), dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in rule.get("references", {}).items()),
            "Invalid fork references")
    return rule


def git(*args):
    return subprocess.check_output(["git", *args], cwd=WORK, text=True).rstrip("\n")


def required_os_file(head, path):
    entry = git("ls-tree", head, "--", path)
    require(entry.startswith(("100644 blob ", "100755 blob ")),
            f"Missing required OS file in proposed fork: {path}")
    return git("show", f"{head}:{path}")


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        for key, value in values.items():
            print(f"{key}={value}", file=stream)


def current_valid(old):
    try:
        validate(old, git("rev-list", "--reverse", f"{BASE}..{old}").split())
    except (SystemExit, Exception):
        git("clean", "-fdq")
        return False
    return True


def prepare(verify):
    # Re-fetch trusted refs into a fresh directory. Never import the agent's
    # working directory, Git configuration, hooks or executable scripts.
    if verify and WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    git("init", "-q")
    git("remote", "add", "origin", os.environ["FORK_URL"])
    git("fetch", "--no-tags", RULE["url"], f"refs/heads/{RULE['branch']}:refs/heads/upstream")
    require(git("rev-parse", "upstream") == BASE, "Upstream moved. Hydrate again.")
    old = git("ls-remote", "--heads", "origin", f"refs/heads/{TARGET}").partition("\t")[0]
    if verify:
        require(old == os.environ["EXPECTED_OLD"], "Fork moved during maintenance")
    marker = ""
    if old:
        git("fetch", "--no-tags", "origin", f"refs/heads/{TARGET}:refs/heads/previous")
        require(git("rev-parse", "previous") == old, "Fork moved during fetch")
        marker = git("log", "--first-parent", "--fixed-strings", f"--grep={MARKER}", "-1", "--format=%H", old)
        if marker:
            require(git("show", "-s", "--format=%s", marker) == MARKER, "Invalid patch marker")
            parent = git("rev-parse", f"{marker}^")
            git("merge-base", "--is-ancestor", parent, BASE)
            if parent == BASE:
                if current_valid(old):
                    output(update="false", old=old, head=old, work=WORK, target=TARGET)
                    return
                if verify:
                    has_proposal = ((RESULT / "fork.bundle").is_file()
                                    and (RESULT / "commits").is_file())
                    if not has_proposal:
                        validate(old, git("rev-list", "--reverse", f"{BASE}..{old}").split())
        else:
            git("merge-base", old, BASE)  # legacy fork must share source history

    if verify:
        git("fetch", "--no-tags", str(RESULT / "fork.bundle"), "refs/heads/candidate:refs/heads/candidate")
        head = git("rev-parse", "candidate")
        validate(head, (RESULT / "commits").read_text().split())
        git("symbolic-ref", "HEAD", "refs/heads/candidate")
        output(head=head, stage=f"staging/{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}/{TARGET}")
    else:
        if kind == "sig-rpm":
            for stream, branch in RULE.get("references", {}).items():
                ref = f"refs/heads/{branch}"
                if git("ls-remote", "--heads", RULE["url"], ref):
                    git("fetch", "--no-tags", RULE["url"], f"{ref}:refs/heads/reference-{stream}")
        git("config", "user.name", "OKD source maintenance")
        git("config", "user.email", "okd-os@users.noreply.github.com")
        git("switch", "-q", "-c", "candidate", BASE)
        with (WORK / ".okd-fork").open("x") as identity:
            print(IDENTITY, file=identity)
        git("add", "-f", ".okd-fork")
        git("commit", "-qm", MARKER)
        output(marker=marker)
    output(update="true", old=old, target=TARGET, base=BASE, work=WORK)


def maintain(kind):
    prompts = ROOT / ".github/prompts"
    instructions = "\n\n".join((prompts / f"{p}.md").read_text() for p in ("fork-maintenance", kind))
    context = (f"Target {TARGET}\nUpstream {URL} {BRANCH} {BASE}\n"
               f"Previous tip {os.environ['OLD'] or 'absent'}\nPrevious marker {os.environ['MARKER'] or 'absent'}\n"
               f"New marker {git('rev-parse', 'HEAD')}\n")
    answer = subprocess.check_output([
        "copilot", "-p", f"{instructions}\n\n{context}", "--model", "gpt-6-luna",
        "--no-auto-update", "--no-custom-instructions", "--disable-builtin-mcps",
        "--allow-tool=write", "--allow-tool=shell", "--deny-tool=shell(git push)",
        "--no-ask-user", "-s",
    ], cwd=WORK, text=True)
    # Prefix each line so a model response cannot issue runner commands.
    for line in answer.splitlines():
        print(f"Copilot | {line}")
    reports = [line for line in answer.splitlines() if line.startswith("COMMIT_OIDS:")]
    require(len(reports) == 1 and answer.rstrip().endswith(reports[0]), "Missing final COMMIT_OIDS report")
    commits = reports[0].split()[1:]
    require(commits and all(re.fullmatch("[0-9a-f]{40}", c) for c in commits), "Invalid commit list")
    require(not git("status", "--porcelain") and git("rev-parse", "HEAD") == commits[-1],
            "Uncommitted work or wrong reported tip")
    RESULT.mkdir()
    (RESULT / "commits").write_text("\n".join(commits) + "\n")
    git("bundle", "create", str(RESULT / "fork.bundle"), "refs/heads/candidate", f"^{BASE}")


def validate(head, commits):
    require(commits and commits[-1] == head, "Proposal tip differs from reported tip")
    previous = BASE
    for i, oid in enumerate(commits):
        require(re.fullmatch("[0-9a-f]{40}", oid) and git("show", "-s", "--format=%P", oid) == previous,
                "Commit list must be the complete linear stack on the pinned upstream")
        subject = git("show", "-s", "--format=%s", oid)
        paths = git("diff", "--no-renames", "--name-only", previous, oid).splitlines()
        if i == 0:
            require(subject == MARKER and paths == [".okd-fork"]
                    and git("ls-tree", oid, ".okd-fork").startswith("100644 ")
                    and git("show", f"{oid}:.okd-fork") == IDENTITY,
                    "Invalid fork identity commit")
        else:
            require(not subject.startswith("PATCH/") and paths, "Unexpected marker or empty adaptation")
            for path in paths:
                require(allowed(path) and git("ls-tree", oid, "--", path).startswith(("100644 ", "100755 ")),
                        f"Unexpected fork change: {path}")
        previous = oid
    git("diff", "--check", BASE, head)
    if kind == "os":
        manifest = required_os_file(head, "packages-openshift.yaml")
        build = required_os_file(head, "build-node-image.sh")
        repo = required_os_file(head, "c9s.repo")
        # Read blobs as data. Use the same EL9 repo checks as the install job.
        (WORK / "packages-openshift.yaml").write_text(manifest)
        (WORK / "c9s.repo").write_text(repo)
        policy(SIG, WORK)
        before_cleanup = manifest.partition("rm -rf /var")[0]
        require("history.sqlite" in before_cleanup and "okd-provenance" in before_cleanup
                and "secret.repo" in before_cleanup and "secret.repo" in build
                and "includepkgs=" not in build, "Missing OS repository policy or evidence")
    elif kind == "openshift-rpm":
        if TARGET.startswith("rpms/oc-"):
            require(not re.search(r"(?im)^BuildRequires:\s*goversioninfo\b", git("show", f"{head}:oc.spec")),
                    "oc must use the supplied Go tool")
        else:
            require(re.search(r"(?m)^(Provides|Name):\s*ose-crio-credential-provider\b",
                              git("show", f"{head}:crio-credential-provider.spec")), "Missing OS capability")


def allowed(path):
    for pattern in RULE["paths"]:
        if pattern.endswith("/*"):
            if path.startswith(pattern[:-1]):
                return True
        elif path == pattern:
            return True
    return False


RULE = recipe()
kind = RULE["kind"]
if sys.argv[1] == "agent":
    maintain(kind)
else:
    require(sys.argv[1] in ("prepare", "verify"), "Unknown sync phase")
    prepare(sys.argv[1] == "verify")
