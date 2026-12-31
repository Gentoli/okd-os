# OKD OS

This branch builds and tests a pair of GHCR images, `stream-coreos` and
`driver-toolkit`, for each supported OKD and CentOS Stream target.

**Start [Hydrate OKD targets](.github/workflows/hydrate.yml) on the default
branch.** It runs on relevant pushes, manual dispatch, and the 1st and 15th at
06:17 UTC. Fork maintenance has no separate schedule. Every sync is a reusable
workflow job in the hydration run. GitHub waits on `needs` without holding a
runner or polling another run.

```mermaid
flowchart TD
    subgraph hydrate["hydrate.yml · default branch"]
        Start(["Push, schedule or manual release"]) --> Select[Pin CoreOS config and COSA]
        Select --> Core[Call sync-fork.yml for coreos/c9s]
        Core --> Base[Call build-scos-base.yml for base and VM digests]
    end
    subgraph target["target.yml · one call per target"]
        Base --> Resolve[Resolve sources and strategy]
        Manual(["Manual RPM reproduction"]) --> Resolve
        Resolve -->|Compose| OS[Sync maintained OS]
        Resolve -->|Fallback only| RPM[Sync required SIG forks]
        Resolve -->|Direct inputs| Render[Render and check build.yml twice]
        Resolve -->|No c10s match| Skip[Report skip]
        OS --> Render
        RPM --> Render
        Render --> Commit[Commit rendered branch and tag]
    end
    subgraph run["build.yml · native Actions run at build tag"]
        Commit -->|workflow_dispatch| Build[Execute the selected graph]
    end
```

The base workflow checks the signed config, base recipe and COSA digest.
It reuses a matching pair only when both GHCR images carry the same build
identifier. Otherwise it builds both from the synchronized config with COSA.
The base and VM are shared prerequisites. Target-specific failures are isolated
by `fail-fast: false`.

## Branches and ownership

| Ref | Contents and update rule |
| --- | --- |
| Default branch | Reviewed Kotlin and scripts, hydration workflows and a dispatch entry at `.github/workflows/build.yml`. |
| `coreos/c9s` | Local patch stack on `coreos/rhel-coreos-config:main`. The checked-out fork includes the SCOS patch. |
| `okd/os-4.20`, `okd/os-4.22` | Patches on matching `openshift/os:release-*` branches. Synced only for composition. |
| `rpms/<project>-el9-<version>` | Compatibility patches on a Cloud SIG fallback. Exact and shared sources are pinned directly. |
| `source/<fork>/<sha>` | Retention tag for each consumed fork commit, including commits later rebased away. |
| `rendered/<target>` | Independent linear history of generated workflows and the exact runtime files they use. Manual runs use `rendered/rpms-<target>` or `rendered/kola-<target>`. |
| `build/<target>/<sha>` | Tag for dispatch and retry. Manual targets use the same prefixes as their rendered branches. |

[Source sync](scripts/sync.sh) expects a seeded fork with a
`PATCH/<upstream-branch>` marker. It replays the marker and local commits
when upstream advances. A missing seed, moved upstream, divergent history or
replay conflict stops that dependency for review. The signing action recreates
the commits on a temporary branch. The workflow compares trees and uses a Git
lease to update the fork. Never merge a fork into the default branch.

## Render and execute

All `.kts` files are static. [Target policy](pipeline/targets.kts) and
[resolution](pipeline/resolve.main.kts) select pinned inputs. After the required
syncs, [the renderer](pipeline/build.main.kts) uses github-workflows-kt to emit
the only generated file, `.github/workflows/build.yml`. Each package gets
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
  kernels. Only a successful current plan may move both stable tags. Registry
  writes are sequential. Rerun a failed publication to reconcile the pair.
- An unchanged rendered tree reuses its commit. Hydration skips dispatch if
  both stable images already reference it. `force` reruns that plan and
  `rebuild_base` bypasses the base cache. Individual RPM jobs are rebuilt on
  a changed compose plan. External package repositories remain live.

A successful dispatch means GitHub accepted the request. Check the separate
target run for its result. Use Actions rerun on that run to retry the same
commit. A new hydration resolves upstream again.

## GitHub setup

1. Make this tree the default branch when ready. Preserve the existing fork
   refs and their full histories. Allow Actions to create staging branches,
   maintain the fork refs and create source tags.
2. Install a GitHub App for this repository with Contents, Workflows and
   Actions write access. Configure the repository variable `HYDRATION_APP_ID`
   and secret `HYDRATION_APP_PRIVATE_KEY`. Only the dispatch job mints the
   app token for publishing workflow changes and dispatching tags. Restrict
   writes to `rendered/*` and protect `build/**` and `source/**` against edits
   and deletion. Allow GHCR package access for the repository token.
3. Use Linux runners with Podman. COSA and Kola require KVM and FUSE.
   Run `mode=rpms` for package-only testing. For `mode=kola`, select one target
   and supply a GHCR node pullspec pinned by digest. Kola compares it with
   that version's current stable upstream image. Neither manual mode promotes.

## Local checks

Use Java 21 or newer, Kotlin 2.5 with `kotlinr`, Python 3 with PyYAML, jq,
Git, actionlint and ShellCheck. The first Kotlin render fetches the pinned
workflow-kt dependency from Maven Central. Keep the two `origin/okd/os-*`
remote-tracking branches available for the policy tests.

```sh
actionlint .github/workflows/*.yml
shellcheck scripts/*.sh tests/*.sh
python3 tests/test_pipeline.py
# Also requires rpm, rpmbuild and createrepo_c
bash tests/rpm-smoke.sh
```

The integration suite substitutes release, registry and upstream responses.
It runs the real Kotlin scripts, lints generated workflows and exercises fork
replay, conflict handling and publication against temporary Git repositories.
The RPM smoke test creates nine small RPMs and checks a same-version
substitution in a temporary RPM database. Neither suite pushes to GitHub,
publishes images or boots a VM.
