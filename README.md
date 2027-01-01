# OKD OS

This branch builds and tests a pair of GHCR images, `stream-coreos` and
`driver-toolkit`, for each supported OKD and CentOS Stream target.

**Start [Hydrate OKD targets](.github/workflows/hydrate.yaml) on the default
branch.** It runs on relevant pushes, manual dispatch, and the 1st and 15th at
06:17 UTC. Fork maintenance has no separate schedule. Every sync is a reusable
workflow job in the hydration run. GitHub waits on `needs` without holding a
runner or polling another run.

```mermaid
flowchart TD
    subgraph hydrate["hydrate.yaml · default branch"]
        Start(["Push, schedule or manual release"]) --> Select[Pin CoreOS config and COSA]
        Select --> Core[Call sync-fork.yaml for coreos/c9s]
        Core --> Base[Call build-scos-base.yaml for base and VM digests]
    end
    subgraph target["target.yaml · one call per target"]
        Base --> Resolve[Resolve sources and strategy]
        Manual(["Manual RPM reproduction"]) --> Resolve
        Resolve -->|Compose| OS[Sync maintained OS]
        Resolve -->|Compose or RPM run| CLI[Sync oc fork]
        Resolve -->|4.22 RPM jobs| Provider[Sync CRI-O credential provider fork]
        Resolve -->|Fallback only| RPM[Sync required SIG forks]
        Resolve -->|Reuse or Kola| Render[Render and check build.yaml twice]
        Resolve -->|No c10s match| Skip[Report skip]
        OS --> Render
        CLI --> Render
        Provider --> Render
        RPM --> Render
        Render --> Commit[Commit rendered branch and tag]
    end
    subgraph run["build.yaml · native Actions run at build tag"]
        Commit -->|workflow_dispatch| Build[Execute the selected graph]
    end
```

The base workflow checks the signed config, base recipe and COSA digest.
It reuses a matching pair only when both GHCR images carry the same build
identifier and their `pw.dos.okd.buitl-at` label is no older than seven days.
Otherwise it builds both from the synchronized config with COSA. The base and
VM are shared prerequisites. Target-specific failures are isolated by
`fail-fast: false`.

## Branches and ownership

| Ref | Contents and update rule |
| --- | --- |
| Default branch | Reviewed Kotlin and scripts, hydration workflows and a dispatch entry at `.github/workflows/build.yaml`. |
| `coreos/c9s` | Local patch stack on `coreos/rhel-coreos-config:main`. The checked-out fork includes the SCOS patch. |
| `okd/os-4.20`, `okd/os-4.22` | EL9 repository selection and DNF history retention on `openshift/os:release-*`. Synced only for composition. |
| `rpms/oc-4.20`, `rpms/oc-4.22` | Drop the goversioninfo RPM dependency from `openshift/oc:release-*`. The build installs the pinned Go tool. |
| `rpms/crio-credential-provider-4.22` | Add the `ose-crio-credential-provider` capability required by the OS to `openshift/crio-credential-provider:release-4.22`. |
| `rpms/<project>-el9-<version>` | Compatibility patches on a Cloud SIG fallback. Exact and shared sources are pinned directly. |
| `source/<fork>/<sha>` | Retention tag for each consumed fork commit, including commits later rebased away. |
| `rendered/<target>` | Independent linear history of generated workflows and the exact runtime files they use. Manual runs use `rendered/rpms-<target>` or `rendered/kola-<target>`. |
| `build/<target>/<sha>` | Tag for dispatch and retry. Manual targets use the same prefixes as their rendered branches. |

[`pipeline/targets.kts`](pipeline/targets.kts) declares build targets, fork
rules, upstream URLs and branches, allowed patch paths, and Cloud SIG
exact/shared/fallback branch rules. Before resolution, the `mirrors` job
refreshes every fixed upstream branch into `Gentoli/okd-os-mirrors` under
`upstream/<owner>/<repo>/<branch>`; resolution and builds read those pinned
mirror refs. Fork branches and source tags stay in this repository.
`pipeline/resolve.main.kts` passes each non-CoreOS fork rule to
`sync-fork.yaml`, which gives it to `scripts/sync.py`. The `coreos/c9s` mapping
remains hardcoded in the hydration shell and sync fallback.

## Agentic fork maintenance

[Sync fork](.github/workflows/sync-fork.yaml) runs inside hydration. A current
fork reuses its pinned SHA without a Copilot request. Every new fork, legacy
fork without a marker, or upstream advance gets an agent review, including
clean rebases. The two CentOS targets share the same 4.22 OpenShift forks.

```mermaid
flowchart TD
    subgraph run["sync-fork.yaml · one job, read-only GitHub token"]
        Check[Check upstream and fork history] -->|Current| Reuse[Reuse SHA]
        Check -->|New or stale| Marker[Prepare marker on pinned upstream]
        Marker --> Review[Copilot reviews patches and resolves conflicts]
        Review --> Bundle[Git bundle and ordered commit IDs]
        Bundle --> Verify[Re-fetch and validate stack]
        Verify --> App[Mint app token]
        App --> Sign[Sign on staging branch]
        Sign --> Publish[Check signed tree or fall back unsigned, publish with lease]
        Publish --> Pin[Retain source tag and return SHA]
        Reuse --> Pin
    end
    Pin --> Render[Render dependent workflows]
```

The [shared prompt](.github/prompts/fork-maintenance.md) is paired with the
[CoreOS](.github/prompts/coreos.md), [OS](.github/prompts/os.md),
[OpenShift RPM](.github/prompts/openshift-rpm.md) or
[Cloud SIG](.github/prompts/sig-rpm.md) recipe. The agent reviews upstream
changes, revises or drops obsolete patches and reports `COMMIT_OIDS`.
If it cannot resolve a conflict, the dependent build stops before signing.
Review the maintenance log, correct the fork or recipe and rerun hydration.

The first commit above upstream has subject `PATCH/<upstream-branch>`.
[Source sync](scripts/sync.py) recognizes existing markers. On creation or
refresh it writes the fork name, upstream URL and branch to `.okd-fork` in the
marker commit. Keep adjustments in later, separate commits. The publisher
checks the parent chain, identity, allowed paths and relevant package or OS
requirements. It rejects stale inputs and mismatched signed trees. Signing is
best effort: if the signing action cannot push the stack, the validated
candidate is published unsigned with a warning. The renderer records the
upstream revision in `SOURCE_BASE` for maintained RPMs and requires the exact
fork SHA. Build jobs consume that commit unchanged.

## RPM sources and builders

[Target recipes](pipeline/targets.kts) select a repository, spec, builder and
artifact path. Each OpenShift job checks out the resolved release commit and
uses the spec in that checkout. The jobs run in parallel on GitHub runners.

| Source | Spec | Build command |
|---|---|---|
| openshift/kubernetes | `openshift.spec` | `SKIP_DIST=0 ./openshift-hack/build-rpms.sh` |
| openshift/oc | `oc.spec` | `make rpm-build RPM_BUILDFLAGS=-bb` with pinned version and commit |
| openshift/cloud-provider-aws | `ecr-credential-provider.spec` | [rpmbuild](scripts/provider.sh) |
| openshift/cloud-provider-azure | `acr-credential-provider.spec` | [rpmbuild](scripts/provider.sh) |
| openshift/cloud-provider-gcp | `gcr-credential-provider.spec` | [rpmbuild](scripts/provider.sh) |
| openshift/crio-credential-provider (4.22) | `crio-credential-provider.spec` | [rpmbuild](scripts/provider.sh) |
| CentOS Cloud SIG | `SPECS/{cri-o,cri-tools,conmon-rs}.spec` | [centpkg-sig sources and rpmbuild](scripts/sig.sh) |

OpenShift classifies the three runtime packages as external in
[4.20](https://github.com/openshift-eng/ocp-build-data/blob/openshift-4.20/group.yml)
and [4.22](https://github.com/openshift-eng/ocp-build-data/blob/openshift-4.22/group.yml).
Their jobs use the OKD SIG specs and matching lookaside sources, including
the maintained EL9 forks when needed.

Kubernetes derives its version from the hyperkube Dockerfile. The renderer
uses the numeric OKD release for `oc`, falling back to `<major>.<minor>.0` for
standalone RPM runs without a payload. The oc job installs goversioninfo
v1.7.0 with Go for the Windows client build.

Only binary RPMs go to the shared repository job. It rebuilds the index once
for the complete set, including the Kubernetes packages. The install and node
composition jobs use that same repository.

## Render and execute

All `.kts` files are static. [Target policy](pipeline/targets.kts) and
[resolution](pipeline/resolve.main.kts) select pinned inputs. After the required
syncs, [the renderer](pipeline/build.main.kts) uses github-workflows-kt to emit
the only generated file, `.github/workflows/build.yaml`. Each package gets
its own job. The rendered YAML contains the resolved inputs and dependencies.
It uses native Actions runners without Kotlin at build time.

- A matching payload goes straight to overlays. A missing c9s match triggers
  composition. A missing c10s match skips that target. Discovery errors fail.
- Composition waits for all RPMs. The install test and OS build consume the
  same checksummed repository. The local filter includes `cri-o`, `cri-tools`
  and `conmon-rs`. Competing repositories exclude local packages. Both stages
  compare installed package identities, header and payload digests against the
  built RPMs. The OS fork patch removes the second allowlist that previously
  hid the local EL9 packages and drops the competing Cloud SIG repository.
  It saves DNF history before OS cleanup removes `/var`. The compose job checks
  the saved policy byte for byte and requires the latest successful transaction
  for each local package to name `okd-rpm-build` as its source.
- Native jobs build candidate images, run Kola and compare node and toolkit
  kernels. Candidate Kola failures fail the run; upstream comparison failures
  warn so a known-broken upstream image does not block a repaired candidate.
  Only a successful current plan may move both stable tags. Registry writes
  are sequential. Rerun a failed publication to reconcile the pair.
- An unchanged rendered tree reuses its commit. Hydration skips dispatch if
  both stable images already reference it. `force` reruns that plan and
  `rebuild_base` bypasses the base cache. Individual RPM jobs are rebuilt on
  a changed compose plan. External package repositories remain live.

A successful dispatch means GitHub accepted the request. Check the separate
target run for its result. Use Actions rerun on that run to retry the same
commit. A new hydration resolves upstream again.

## GitHub setup

1. Preserve existing fork histories when making this the default branch.
   Missing forks will be created during hydration. Allow Actions to maintain
   fork refs, staging branches and source tags. Enable [Copilot CLI in Actions](https://docs.github.com/en/copilot/how-tos/copilot-cli/use-copilot-cli-in-actions)
   and access to the configured model, `gpt-6-luna`. Only the maintenance
   runner invokes Copilot. No model credentials are needed for local tests.
2. Install a GitHub App with Contents and Workflows write access to this
   repository and `Gentoli/okd-os-mirrors` (with Actions disabled on the mirror
   repository). Configure the repository variable `MAINTENANCE_APP_ID` and the
   secret `MAINTENANCE_APP_PRIVATE_KEY`. The app token updates mirror refs and
   publishes fork and rendered refs. The workflow token's `actions: write`
   permission dispatches tags, and the read-only workflow token is passed to
   Copilot CLI as `COPILOT_GITHUB_TOKEN`. Restrict writes to `rendered/*` and
   protect `build/**` and `source/**` against edits and deletion. Allow GHCR
   package access for the repository token.
3. Use Linux runners with Podman. COSA and Kola require KVM and FUSE.
   Run `mode=rpms` for package-only testing. For `mode=kola`, select one target
   and supply a GHCR node pullspec pinned by digest. Kola compares it with
   that version's current stable upstream image. Neither manual mode promotes.

## Local checks

Use Java 21 or newer, Kotlin 2.5 with `kotlinr`, Python 3 with PyYAML, jq,
Git, actionlint and ShellCheck. The first Kotlin render fetches the pinned
workflow-kt dependency from Maven Central. The branch tests read the two
`okd/os-*` branches, both `rpms/oc-*` branches and `rpms/crio-credential-provider-4.22`.
They prefer local refs and fall back to the corresponding origin refs.

```sh
actionlint .github/workflows/*.yaml
shellcheck scripts/*.sh tests/*.sh
python3 tests/test_pipeline.py
# Also requires rpm, rpmbuild and createrepo_c
bash tests/rpm-smoke.sh
```

The integration suite substitutes Copilot CLI, release, registry and upstream responses.
It runs the real Kotlin scripts, lints generated workflows and exercises fork
replay, conflict handling and publication against temporary Git repositories.
The RPM smoke test creates nine small RPMs and checks a same-version
substitution in a temporary RPM database. Neither suite pushes to GitHub,
publishes images or boots a VM.
