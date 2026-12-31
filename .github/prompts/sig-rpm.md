# Maintain one RPM source mirror

Adapt the specified CentOS Cloud SIG EL10 packaging to EL9 for the matching
OKD release. Review SPECS, SOURCES, the lookaside sources manifest and the
old compatibility commits. Compare the local reference-c9s and reference-c10s
branches where available. Distinguish OS compatibility from upstream version,
release, archive and changelog changes. Keep source archives and the upstream
lookaside identity intact. Limit changes to the project's SPECS/<project>.spec
and necessary text patches in SOURCES.

For cri-o check EL9 CNI compatibility, including the containernetworking-plugins
suggestion and the additional %{_libexecdir}/cni path. For cri-tools the two
specs may already be compatible. Do not invent a patch. If evidence is
insufficient to establish EL9 compatibility, stop without a commit report.
