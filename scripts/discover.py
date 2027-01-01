"""Resolve the latest stable OKD release, payload, and source stream metadata."""
import json
import os
import re
import subprocess
import sys

RELEASE = re.compile(r"^4\.[0-9]+\.[0-9]+-okd-scos\.[0-9]+$")
PAYLOAD = re.compile(r"^quay.io/okd/scos-release@sha256:[a-f0-9]{64}$")
IMAGE = re.compile(r"^quay.io/okd/[a-z0-9._/-]+@sha256:[a-f0-9]{64}$")


def run(*args):
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip(), file=sys.stderr)
        raise SystemExit(result.returncode or 1)
    return result.stdout.strip()


def stream_from_class(value):
    return {
        "centos-9": "c9s",
        "c9s": "c9s",
        "centos-10": "c10s",
        "c10s": "c10s",
    }.get(value, "")


def stream_from_major(value):
    return {"9": "c9s", "10": "c10s"}.get(value, "")


def stream(image):
    if not IMAGE.fullmatch(image):
        return ""
    labels = (json.loads(run("skopeo", "inspect", "--no-tags", f"docker://{image}"))
              .get("Labels") or {})
    # Newer images carry io.openshift.os.streamclass; older ones use
    # com.coreos.stream. Frozen OKD 4.20 base images predate both labels, so
    # fall back to the machine-os major version (9 -> c9s, 10 -> c10s).
    stream_class = labels.get("io.openshift.os.streamclass") or ""
    if stream_class:
        return stream_from_class(stream_class)
    legacy = labels.get("com.coreos.stream") or ""
    if legacy:
        return legacy
    match = re.search(r"(?:^|[ ,])machine-os=([0-9]+)(?:\.|$|[ ,])",
                      labels.get("io.openshift.build.versions") or "")
    if match:
        return stream_from_major(match.group(1))
    match = re.match(r"^v?([0-9]+)\.", labels.get("org.opencontainers.image.version") or "")
    if match:
        return stream_from_major(match.group(1))
    match = re.search(r"\.el([0-9]+)(?:[._-]|$)", labels.get("ostree.linux") or "")
    if match:
        return stream_from_major(match.group(1))
    return ""


def component(release_info, name):
    for tag in release_info.get("references", {}).get("spec", {}).get("tags", []):
        if tag.get("name") == name:
            return tag.get("from", {}).get("name") or ""
    return ""


def discover(version):
    release = None
    for page in range(1, 21):
        releases = json.loads(run("gh", "api", f"repos/okd-project/okd/releases?per_page=100&page={page}"))
        candidates = [
            item for item in releases
            if not item.get("draft") and not item.get("prerelease")
            and str(item.get("tag_name", "")).startswith(f"{version}.")
            and RELEASE.fullmatch(str(item.get("tag_name", "")))
        ]
        if candidates:
            release = max(candidates, key=lambda item: item.get("published_at") or "")
            break
        if len(releases) != 100:
            break
    if release is None:
        print(f"No stable OKD {version} release", file=sys.stderr)
        raise SystemExit(1)

    tag = release["tag_name"]
    match = re.search(r"Pull From:\s*(\S+)", release.get("body") or "")
    if not match or not PAYLOAD.fullmatch(match.group(1)):
        print(f"Invalid OKD {version} release payload", file=sys.stderr)
        raise SystemExit(1)
    payload = match.group(1)
    revision = run("gh", "api", f"repos/okd-project/okd/commits/{tag}", "--jq", ".sha")

    # Inspect one payload document. A failed pull must never select the fallback path.
    release_info = json.loads(run("oc", "adm", "release", "info", "-o", "json", payload))
    node = component(release_info, "stream-coreos")
    dtk = component(release_info, "driver-toolkit")
    node_stream = ""
    dtk_stream = ""
    if os.environ.get("BUILD_MODE") != "kola":
        if node:
            node_stream = stream(node)
            if not node_stream:
                print("Missing node stream label", file=sys.stderr)
                raise SystemExit(1)
        if dtk:
            dtk_stream = stream(dtk)

    print(f"RELEASE_TAG={tag}")
    print(f"RELEASE_SHA={revision}")
    print(f"PAYLOAD={payload}")
    print(f"UPSTREAM={node}")
    print(f"NODE_STREAM={node_stream}")
    print(f"TOOLKIT={dtk}")
    print(f"DTK_STREAM={dtk_stream}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: discover.py <version>")
    discover(sys.argv[1])
