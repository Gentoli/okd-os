# /// script
# requires-python = ">=3.10"
# dependencies = ["PyYAML==6.0.4"]
# ///
"""One artifact and one DNF policy for install tests and OS composition."""
import configparser
import os
from pathlib import Path
import re
import shutil
import subprocess

import yaml

BASE_QUERY = "%{NAME} %{EPOCHNUM} %{VERSION} %{RELEASE} %{ARCH} %{SHA1HEADER} "
QUERY = BASE_QUERY + "%{PAYLOADDIGEST}\\n"
RPM6_QUERY = BASE_QUERY + "%{PAYLOADSHA256}\\n"
SIG = {"cri-o", "cri-tools", "conmon-rs"}


def query_rpm(path, query=None):
    candidates = (QUERY, RPM6_QUERY) if query is None else (query,)
    for candidate in candidates:
        result = subprocess.run(
            ["rpm", "-qp", "--qf", candidate, str(path)],
            capture_output=True, text=True,
        )
        # RPM 6 reports an unknown --qf tag on stderr but may still exit 0.
        if result.returncode == 0 and len(result.stdout.split()) == 7:
            return candidate, result.stdout.strip()
    raise RuntimeError(result.stderr.strip() or f"rpm query failed for {path}")


def policy(names, source):
    local = "okd-rpm-build"
    expected = {local, "c9s-baseos", "c9s-appstream", "c9s-sig-nfv"}
    manifest = yaml.safe_load((source / "packages-openshift.yaml").read_text())
    if not isinstance(manifest, dict):
        raise ValueError("Unexpected OS manifest layout")
    entries = manifest.get("conditional-include")
    if not isinstance(entries, list):
        raise ValueError("Missing conditional-include list")
    matches = [
        entry for entry in entries
        if isinstance(entry, dict) and entry.get("if") == 'osversion == "centos-9"'
    ]
    if len(matches) != 1:
        raise ValueError(
            f'Expected exactly one conditional entry for osversion == "centos-9", found {len(matches)}'
        )
    include = matches[0].get("include")
    if not isinstance(include, dict):
        raise ValueError("Missing CentOS 9 include block")
    ids = include.get("repos")
    if not isinstance(ids, list) or not all(isinstance(repo, str) for repo in ids):
        raise ValueError(f"Unexpected CentOS 9 repository list: {ids}")
    if len(ids) != len(set(ids)) or set(ids) != expected:
        raise ValueError(f"Review unexpected CentOS 9 repositories: {ids}")
    upstream = configparser.ConfigParser(interpolation=None)
    upstream.read(source / "c9s.repo")
    config = configparser.ConfigParser(interpolation=None)
    packages = ",".join(sorted(names))
    for repo in ids:
        if repo != local:
            config[repo] = dict(upstream[repo], enabled="1", excludepkgs=packages)
    config[local] = dict(name="OKD build artifacts", enabled="1", gpgcheck="0",
                         baseurl="file:///run/okd-rpms", includepkgs=packages)
    return config


def assemble():
    repo = Path("repo")
    repo.mkdir()
    required = SIG | {"openshift-clients", "openshift-kubelet"} | set(os.environ["PROVIDERS"].split())
    inventory = {}
    query = None
    for path in sorted(Path("packages").rglob("*.rpm")):
        query, line = query_rpm(path, query)
        name, _, _, _, arch, header, payload = line.split()
        if arch not in {"x86_64", "noarch"} or "-debuginfo" in name or "-debugsource" in name:
            continue
        if not re.fullmatch(r"[\w+.-]+", name) or name in inventory or "(none)" in (header, payload):
            raise ValueError(f"Invalid or ambiguous RPM: {line}")
        inventory[name] = line
        shutil.copyfile(path, repo / f"{name}.rpm")
    if required - inventory.keys():
        raise ValueError(f"Missing local packages: {required - inventory.keys()}")
    (repo / "expected").write_text("".join(inventory[name] + "\n" for name in sorted(required)))
    (repo / "query").write_text(QUERY)
    if os.environ["STRATEGY"] == "compose":
        config = policy(inventory.keys(), Path("os"))
        with (repo / "okd.repo").open("w") as f:
            config.write(f, space_around_delimiters=False)
    else:
        (repo / "okd.repo").write_text("[okd-local]\nname=OKD\nbaseurl=file:///run/okd-rpms\ngpgcheck=0\n")
    subprocess.run(["createrepo_c", "."], cwd=repo, check=True)


if __name__ == "__main__":
    assemble()
