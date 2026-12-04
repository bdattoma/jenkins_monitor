# Plan: Capture human-retriggered child builds in `--include-children`

**Date:** 2026-12-03
**Repo:** `~/Documents/Projects/utils-projects/jenkins_monitor`
**Status:** planned, not yet implemented

---

## Context

The monitor's `--include-children` discovers child builds by parsing each watched
parent's **console output** for lines like:

```
Starting building: rhoai » autotrigger-smoke #1562
Triggering a new build of rhoai » autotrigger-smoke #1562
```

(see `get_triggered_builds()` in `jenkins_monitor.py`)

Human-retriggered builds (Rebuild plugin / replay) never generate such a line in
any parent console — the parent already finished — so they are structurally
invisible to console-based discovery.

### The triggering example

`https://jenkins.rh-ods.com/job/rhoai/job/autotrigger-smoke/1562/` was missing
from the output even though it matched all filters. Verified facts:

- #1562 is a **manual rebuild** by user `jdanek`: causes show
  `RebuildCause: Rebuilds build #1,561` + `UserIdCause` + a **replayed**
  `BuildUpstreamCause` pointing at `devops/nightly-autotrigger` **#2565**
- No watched parent's console ever mentions #1562:
  - nightly-autotrigger #2565 → triggered `#1559`
  - nightly-autotrigger #2566 → triggered `#1564`
  - nightly-autotrigger #2567 → triggered `#1565`
  - #1560–#1563 were all rebuilds
- So the child build **knows its lineage** (in its causes) — we just never look at it.

### Already completed (do not redo)

The same debugging session fixed a separate issue: stages that swallow errors.
`rhoai-test-flow` pipelines wrap failing steps in `catchError()`, so a stage can
have wfapi status `SUCCESS` while an inner flow node (`"Error signal"`) is
`FAILED`. `get_failed_stages()` now fetches node-level
`/execution/node/{id}/wfapi/describe` for stages preceding the first run-level
FAILED stage and marks them failed (matches Jenkins' Pipeline Overview). This is
marked **TEMPORARY WORKAROUND** in the code — remove when the Jenkins pipelines
propagate failures properly. Verified with #18008/#18011.

---

## Decisions (confirmed with user)

1. **Fold into `--include-children`** — no new flag. Semantics: "everything the
   watched jobs spawned, including human retriggers".
2. **Match on both signals**: `BuildUpstreamCause` referencing a watched parent
   build **and** `RebuildCause` chains pointing at builds already in the child set.

---

## Implementation

### 1. New helper: `fetch_job_builds_causes(server, child_job, sweep_limit=50, debug=False)`

One batched tree request per child job (same technique as `fetch_job_builds`):

```
GET /job/<child_path>/api/json?tree=builds[number,actions[causes]]{0,50}
```

- Go through `server.jenkins_request()` so auth/SSL settings apply (existing pattern).
- Returns a list of `{number, causes}` dicts, newest first.
- `actions[].causes` entries carry `_class`, `upstreamProject`, `upstreamBuild`,
  `shortDescription` (present on `BuildUpstreamCause` and `RebuildCause`).

### 2. New matching step in `get_builds()` Phase 4

Insert **after** console discovery populates `child_refs` (4a) and **before** the
child info fetch (4b):

1. Collect the **unique child job names** from `child_refs` keys.
2. For each child job (sequential loop — typically 1–5 jobs, avoids nested
   thread-pool usage / deadlock risk), call `fetch_job_builds_causes()`.
3. Link a swept build `(child_job, num)` to a parent when either:
   - **Upstream cause:** some cause has
     `upstreamProject.lower() == watched_job.lower()` (case-insensitive: folder
     was renamed `RHOAI` → `rhoai` and case differs between console/API names)
     and `upstreamBuild` ∈ the fetched parent build numbers → parent is that
     parent build. Catches #1562 via its replayed `BuildUpstreamCause`.
   - **Rebuild chain:** a `RebuildCause` has `upstreamProject == <same child
     job>` and `upstreamBuild` ∈ already-known child numbers of that job →
     inherit that build's parent. Process candidates in **ascending build
     number** so rebuild-of-rebuild chains resolve transitively.
4. Merge new entries into `child_refs` with `setdefault` semantics — existing
   (console-discovered) keys win, so no duplicates.
5. Everything downstream is unchanged: 4b info fetch, 4c failed stages, 4d row
   assembly, parameter/stage filters, watch-mode `NEW` markers. #1562 will then
   render with `Parent: nightly-autotrigger #2565`.

### 3. Bounds

- Sweep only the child job's last **50** builds (constant, easy to tune).
- Skip builds already present in `child_refs`.
- Builds still running (`result: null`) are fine — existing child handling
  supports RUNNING rows.

### 4. Docs (README.md)

- `--include-children` feature section: mention that human-retriggered rebuilds
  are also captured via build causes.
- `Troubleshooting → Child Jobs Not Detected`: add bullets:
  - rebuilds/replays are found via build causes (upstream cause / rebuild chain)
  - a completely fresh manual run ("Build with Parameters", no rebuild) has **no
    causal link** to any parent and can only be captured by watching that job
    directly via `--job`

---

## Known limitation (tell the user, don't try to solve)

A completely fresh manual run of a child job (no rebuild, no upstream replay)
has no causal link to any parent. It is genuinely nobody's child — only direct
watching (`--job rhoai/autotrigger-smoke`) captures it.

## Pre-existing caveat noticed during diagnosis (out of scope)

`get_all_builds()` runs `get_builds()` tasks on the shared `ParallelFetcher`
pool, and `get_builds()` itself calls `fetcher.run()` inside Phases 2/4. With
`--parallel > 1` and multiple watched jobs this can deadlock (all workers
blocked waiting on nested submissions to the same pool). Default `parallel=1`
runs inline, so it doesn't bite by default. Worth a separate fix later.

---

## Verification

Credentials: `JENKINS_TOKEN` env var, user `bdattoma`, server needs
`--no-verify-ssl`.

```bash
# 1. The new capability: #1562 must appear under nightly-autotrigger #2565
uv run jenkins_monitor.py \
  --url https://jenkins.rh-ods.com --user bdattoma \
  --job devops/nightly-autotrigger -c \
  -f INSTALL_CLUSTER=true \
  --limit 10 --no-save --no-verify-ssl

# 2. Regression check: console-discovered children still appear, exactly once
uv run jenkins_monitor.py \
  --url https://jenkins.rh-ods.com --user bdattoma \
  --job devops/rhoai-test-flow -s "Install new cluster" \
  --limit 80 --no-save --no-verify-ssl
```

Success criteria:
- #1562 shows as a FAILURE row with `Parent` = `nightly-autotrigger #2565`
- #1559 / #1564 / #1565 (console-discovered) still present, no duplicates
- rhoai-test-flow run unchanged vs. today's output (25 matching builds)
