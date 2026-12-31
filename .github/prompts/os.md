# OpenShift OS layer

Maintain CentOS Stream 9 support for the target release. Preserve native node
image construction, labels, metadata, kernel and postprocessing. Limit edits
to build-node-image.sh, packages-openshift.yaml, c9s.repo and extensions/centos-9.yaml.

`c9s.repo` is required even when the new upstream base omits it; upstream has
dropped CentOS Stream 9 support and may only provide c10s.repo. Restore c9s.repo
from the previous fork when available (for example `git show previous:c9s.repo`),
or recreate the complete CentOS Stream 9 repository definitions using
mirror.stream.centos.org URLs and the standard CentOS GPG keys. Keep the
c9s-baseos, c9s-appstream, c9s-nfv, c9s-rt, c9s-extras-common, c9s-sig-nfv and
c9s-sig-virtualization sections. Do not substitute c10s.repo or add a competing
Cloud SIG/OKD repository such as c9s-sig-cloud-okd. Keep
extensions/centos-9.yaml consistent with these c9s repository IDs instead of
upstream mirror names.

Use the complete repository policy supplied as /etc/yum.repos.d/secret.repo.
Do not introduce another allowlist or a competing Cloud SIG repository.
Enable exactly c9s-baseos, c9s-appstream, c9s-sig-nfv and okd-rpm-build in
the centos-9 stanza. Ensure cri-o, cri-tools and conmon-rs are requested.
Before /var cleanup retain DNF history.sqlite and any sidecars plus secret.repo
under /usr/share/okd-provenance. Preserve all other OS variants and tests.
