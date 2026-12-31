"""Apply this patch on the maintained OS branch, before signing it."""
from pathlib import Path
import re
import sys

path = Path(sys.argv[1])
text = path.read_text()
start = text.index("source /etc/os-release\n") + len("source /etc/os-release\n")
end = text.index("# XXX: patch cri-o spec", start)
replacement = """
# okd-os supplies the complete set via the Containerfile secret.
test -s /etc/yum.repos.d/secret.repo

"""
block = text[start:end]
if block != replacement:
    if block.count("includepkgs=") != 1 or "okd.repo.tmp" not in block:
        sys.exit("Unknown OS repository setup. Review the upstream changes.")
    path.write_text(text[:start] + replacement + text[end:])

# Keep the CentOS 9 treefile and the test's enabled repo set identical.
manifest = path.with_name("packages-openshift.yaml")
text = manifest.read_text()
start = text.index('  - if: osversion == "centos-9"')
end = text.index('  - if:', start + 1)
stanza = text[start:end]
stanza = stanza.replace("        - c9s-sig-cloud-okd\n", "")
stanza = re.sub(r"(?m)^        - rhel-9\.\d+-server-ose-4\.\d+-okd$",
                "        - okd-rpm-build", stanza)
text = text[:start] + stanza + text[end:]

# The original postprocess deletes DNF's database along with the rest of /var.
cleanup = "      rm -rf /var && mkdir /var"
evidence = """      test -s /var/lib/dnf/history.sqlite
      mkdir -p /usr/share/okd-provenance
      cp /var/lib/dnf/history.sqlite* /etc/yum.repos.d/secret.repo /usr/share/okd-provenance/
"""
if text.count(cleanup) != 1 or "        - okd-rpm-build\n" not in stanza:
    sys.exit("Review upstream CentOS postprocessing and repository names.")
if evidence not in text:
    text = text.replace(cleanup, evidence + cleanup)
manifest.write_text(text)
