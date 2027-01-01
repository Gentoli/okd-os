# Ref lifecycle and retention policy

This document records the ref ownership, rendered-branch model, retention,
and cleanup policy for `Gentoli/okd-os` and `Gentoli/okd-os-mirrors`.

## Repository ownership

### `Gentoli/okd-os`

Holds pipeline code and the active rendered state only:

| Ref | Purpose | Lifecycle |
| --- | --- | --- |
| Default branch (`v2`) | Pipeline Kotlin DSL, scripts, workflows, prompts, tests, docs. | Normal reviewed history. |
| `rendered/<key>` | One long-running active branch per workflow key: `<target>` for release (`4.20-c9s`, `4.22-c9s`, `4.22-c10s`), and `rpms-<target>` / `kola-<target>` for manual modes. | Append-only linear history. A push to this branch triggers the rendered `build.yaml` workflow directly. Never force-pushed or rewritten. |
| `rendered/<key>` retired | Decommissioned target/mode. | Delete after target removal plus 30-day grace period. |

No fork branches and no fork `source/*` tags remain in `okd-os` after cutover.
Legacy `build/**` tags are no longer created.

### `Gentoli/okd-os-mirrors`

GitHub Actions are disabled on this repository. It is written only by the
maintenance app installation token (Contents + Workflows write), by trusted
jobs; human pushes are not part of the automation contract.

Namespace guarantees:

- `upstream/**` — refreshed upstream branch snapshots.
- Configured fork branch names — maintained signed patch stacks.
- `staging/**` — temporary signing refs.
- `refs/tags/source/**` — immutable retention tags for fork commits.

No other refs may be created by automation.

## Ref lifecycle

### 1. Upstream mirror branches

```
upstream/<owner>/<repo>/<branch>
```

- The exact set is derived from the fixed Kotlin source policy
  (`pipeline/targets.kts`, `mirrorSources`); CoreOS remains the explicit shell
  source entry.
- Refreshed once at the beginning of every hydration, before resolution, by
  the `mirrors` job. All resolve/sync/build steps read the resulting snapshot.
- Each refresh is an exact update to the upstream branch head using
  `--force-with-lease` so upstream rewrites are mirrored deliberately and
  concurrent writers fail safely.
- Optional branches that are absent upstream are deleted from the mirror.
- Required branches that are absent upstream fail hydration before any fork is
  updated.
- Branches are removed when they are no longer referenced by any target,
  source rule, or reference rule in the Kotlin policy.
- No age-based deletion: while a target or rule references a branch, its
  mirror ref is maintained.

### 2. Fork branches (patch stacks)

Configured fork branches live in `okd-os-mirrors`:

- `coreos/c9s`
- `okd/os-<version>`
- `rpms/<project>-el9-<version>` (Cloud SIG compatibility fallbacks)
- `rpms/oc-<version>`
- `rpms/crio-credential-provider-<version>`

Rules:

- The exact allowed set is declared by `forkRules` in `pipeline/targets.kts`.
- Created only by `sync-fork` publication; each stack is linear on its pinned
  `upstream/...` commit and starts with the `PATCH/<upstream-branch>` identity
  commit (`.okd-fork`).
- Fork branch updates are signed (when possible) and published with an atomic
  push and `--force-with-lease` against the observed old head. Rebases/refreshes
  are allowed. When an observed old head exists and differs from the published
  head, the same push also includes `source/<target>/<old-head>`, including the
  first refresh of an untagged legacy fork. Both source tag refspecs are
  unforced: an existing tag that names the same commit is a no-op, while a tag
  that names a different commit aborts the entire atomic push, leaving the fork
  branch at its old head.
- Fork branches are not deleted because of age or inactivity while their target
  remains declared in `pipeline/targets.kts`.
- Retirement: remove the target/rule from Kotlin policy first. The retirement
  grace period is 30 days; after that the janitor may delete the fork branch.
- The latest active head of each fork branch is always retained.
- Temporary `staging/<run-id>-<run-attempt>/<target>` branches are used only
  for signed publication, never as long-lived state, and are deleted after the
  attempt.

### 3. Source retention tags

```
source/<target>/<signed-sha>
```

These are immutable provenance anchors for signed fork commits that were
consumed by rendered plans. They live with the fork branches in
`okd-os-mirrors`, not in `okd-os`.

- Created atomically with the fork branch update. The published head receives
  `source/<target>/<new-head>`; an observed old head that differs from the new
  head also receives `source/<target>/<old-head>` in the same push.
- Never moved or rewritten. A tag update is unforced, so a conflicting tag
  aborts the whole atomic publication. If a fork branch is later rebased or
  force-updated, the previous signed commit remains reachable through its tag.
- Never delete a source tag that is referenced by the current head of any
  active `rendered/<key>` branch.
- Retention policy (janitor):
  - always retain the tag for the current fork branch head;
  - retain all source tags for the most recent 10 publications per fork
    target;
  - retain all source tags newer than 90 days;
  - tags outside those bounds, and not referenced by an active rendered head,
    may be deleted by the scheduled janitor.
- Keep tags indefinitely if strict historical reproducibility is required;
  changing the window requires updating this document.

### 4. Temporary staging branches

```
staging/<run-id>-<run-attempt>/<target>
```

- Created in `okd-os-mirrors` immediately before signed commit replay.
- Deleted by the same `sync-fork` attempt on success or failure
  (`if: always() && stage succeeded`).
- Reason `okd-os` runs are serialized by workflow concurrency, so **any**
  `staging/**` ref present when a new hydration starts is orphaned from a
  cancelled/crashed run and may be deleted by the `mirrors` job before it
  refreshes upstream refs.
- A janitor sweep also deletes staging refs older than 24 hours as a fallback.

### 5. Rendered branches and dispatch

Rendered-branch model (no proposed-branch flow, no plan SHA):

- One long-running `rendered/<key>` branch per target/mode is the active
  rendered state and the dispatch ref.
- Hydration renders `build.yaml` and creates a linear child commit containing
  the generated workflow plus the exact runtime `Dockerfile*`, `justfile`,
  runtime `scripts/runtime/` modules and Python files, and `out/`
  artifacts. The rendered commit SHA is the complete identity: all
  resolved input SHAs, digests, and plan values are already encoded in
  `build.yaml` and the commit tree.
- Dispatch pushes the new commit to `rendered/<key>` with a plain
  fast-forward push (no force-push). GitHub's `push` event starts the generated
  `build.yaml` from that branch; `workflow_dispatch` is no longer required for
  this flow.
- Unchanged rendered trees reuse the existing parent commit and trigger
  nothing. If a retrigger is needed for `force` or stale candidate images while
  the tree is unchanged, create a new same-tree child commit on the branch so
  the push event fires; do not rewrite history.
- A generated workflow uses branch-based concurrency
  (`build-${{ github.ref_name }}`) with `cancel-in-progress: false`. Release
  compose/reuse share their branch group while manual RPM/Kola modes have
  separate groups. A superseded run may finish building, but promotion refuses
  to run unless `rendered/<target>` head equals the run's `GITHUB_SHA`.
- Rollback is an append-only restore commit on `rendered/<target>` whose tree
  restores an earlier rendered commit (parent = current head), preserving
  history and triggering a normal build. No force-push/rewrite.

### 6. Legacy `build/**` tags

- `build/<key>/<sha>` tags are not created after the push-native cutover.
- Existing tags are immutable history until a 14-day post-cutover grace period
  ends; then they may be deleted by one explicit cleanup change/run.
- New retries use the rendered branch / Actions rerun semantics instead of
  tags.

## Cleanup ownership and cadence

| Trigger | Cleanup action |
| --- | --- |
| Every hydration start (`mirrors` job) | Delete orphan `staging/**` refs in the mirror repo; prune optional `upstream/**` refs absent upstream; add/refresh required upstream refs. |
| Every sync publish | Delete its own staging ref; atomically create/update the fork branch, tag the published head, and tag the previous head when it exists and differs; unforced tag conflicts abort the entire push. |
| Scheduled janitor (weekly) | Delete `staging/**` older than 24h; delete fork branches retired >30 days ago; prune `source/**` tags outside the 90-day/last-10 policy unless referenced by an active rendered head; delete retired `rendered/<key>` branches after 30-day grace; prune legacy `build/**` tags after the 14-day grace period. |
| Manual/admin | Only path for out-of-policy refs in the mirror repo, or deleting retired targets/tags early after review. |

Safety rules for cleanup:

- The janitor only deletes refs matching the managed namespaces/patterns
  above; unknown refs are reported, never auto-deleted.
- Never delete a fork branch whose target is still declared in Kotlin policy.
- Never delete the current fork head or a source tag referenced by an active
  rendered branch head.
- Cleanup uses compare-and-delete / expected-SHA leases; races fail safely.
- Mirror repo GitHub Actions stays disabled; no branch push can execute
  workflow code there.

## Cutover and migration steps

1. **Mirror fork storage first**
   - Change `FORK_URL`, `sync-fork.yaml` staging/sign/publish target repository,
     maintained-fork build checkouts (`pipeline/build.main.kts`), and
     `scripts/runtime/sig.just` fork URL to `Gentoli/okd-os-mirrors`.
   - Publish `source/<target>/<sha>` tags to the mirror as part of the atomic
     fork push.
   - Migrate existing fork branches and source tags from `okd-os` to
     `okd-os-mirrors`; verify SHAs match before switching consumers. Preserve
     each legacy fork head and ensure it is reachable from a
     `source/<target>/<sha>` tag; the first refresh of an untagged fork also
     creates that tag in the same atomic push as the branch update.
2. **Push-native rendered branches**
   - Generated `build.yaml`: trigger on `push` to `rendered/**`; add per-target
     concurrency.
   - `scripts/dispatch.just`: remove `build/**` tag creation and
     `workflow_dispatch`; push `rendered/<key>` with plain fast-forward;
     handle same-tree retrigger as a new child commit.
   - `scripts/runtime/promote.just`: guard on `refs/heads/rendered/<target>` and keep the
     `rendered/<target> HEAD == GITHUB_SHA` superseded check.
   - Remove `DISPATCH_TOKEN`/`actions: write` from hydrate/target dispatch.
3. **Cutover cleanup**
   - After a full successful push-triggered build/promote cycle, delete fork
     branches and source tags from `okd-os`.
   - Start weekly janitor and apply the retention rules above.
   - Delete legacy `build/**` tags after the 14-day grace period.
