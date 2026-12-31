# OpenShift OS layer

Maintain CentOS Stream 9 support for the target release. Preserve native node
image construction, labels, metadata, kernel and postprocessing. Limit edits
to build-node-image.sh, packages-openshift.yaml, c9s.repo and extensions/centos-9.yaml.

Use the complete repository policy supplied as /etc/yum.repos.d/secret.repo.
Do not introduce another allowlist or a competing Cloud SIG repository.
Enable exactly c9s-baseos, c9s-appstream, c9s-sig-nfv and okd-rpm-build in
the centos-9 stanza. Ensure cri-o, cri-tools and conmon-rs are requested.
Before /var cleanup retain DNF history.sqlite and any sidecars plus secret.repo
under /usr/share/okd-provenance. Preserve all other OS variants and tests.
