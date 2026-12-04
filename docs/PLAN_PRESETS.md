# Plan: Preset files for jenkins-monitor

> Written 2026-12-03. Use this file as the spec for implementing presets in a fresh
> session. Everything below is agreed with the user — implement as specced.

## Context (current state of the repo)

`jenkins_monitor.py` is a single-file CLI (click, python-jenkins, Python ≥ 3.11,
run via `uv run jenkins_monitor.py`). Features already implemented:

- One-time and watch mode (`-w`), with refresh status, countdown, screen clearing
- Multiple jobs: `--job` repeatable (required, envvar `JENKINS_JOB`, comma-separated
  values split), per-job error isolation ("warn and continue")
- Parameter filters: `-f KEY=value` (repeatable, AND logic)
- Failed-stage filters: `-s "Stage Name"` (repeatable, OR logic, case-insensitive
  substring match); only FAILURE builds have failed stages, so others are excluded
  when a stage filter is active
- Child jobs: `--include-children` / `-c` — parses parent build console for
  `Starting building: <job> #N` / `Triggering a new build of <job> #N` lines
  (` » ` folder separator converted to `/`), one level deep; children are
  first-class rows with `Parent` column, grouped under their parent; filters apply
  to children even when the parent is filtered out
- Performance: `--parallel` / `-p` (default 4, `show_default=True`):
  - `ThreadedJenkinsServer` proxy: one python-jenkins connection per thread
    (thread-local), because `requests.Session` is not thread-safe
  - `ParallelFetcher`: shared thread pool, persistent across watch refreshes;
    two separate instances (fetcher for per-build requests, job_fetcher for the
    watched jobs) to avoid nested-pool deadlocks
  - `fetch_job_builds()`: batched build details via one
    `/job/<path>/api/json?tree=builds[...]{0,N}` call (uses `allBuilds` when
    limit is None or > 100, since Jenkins caps `builds` at the newest 100);
    falls back to parallel per-build `get_build_info` on failure
  - IMPORTANT: all raw HTTP calls (batched tree fetch, wfapi in
    `get_failed_stages`) MUST go through `server.jenkins_request(req, add_crumb=False)`
    — a raw `server._session.get()` is anonymous on fresh per-thread connections
    and returns 404 for auth-required jobs (this was a real regression, fixed)
- Watch mode displays: `⚠ Job X: ... - skipped` for unfetchable jobs and
  `⚠ Job X: no builds matched the current filters` for jobs contributing no rows
- JSON/CSV export with `job`, `parent_job`, `parent_number` fields
- Docs: `README.md`, `docs/USAGE_EXAMPLES.md`, `docs/WATCH_MODE_GUIDE.md`

## The feature to implement: presets

**Goal**: the command line has grown very long (many `--job`, `-f`, `-s`, tuning
flags). Let users store a configured flag set in a file and select it by name:

```bash
uv run jenkins_monitor.py --preset install-cluster-failures --watch
```

### 1. CLI additions

```
--preset TEXT          Load options from a preset file (see --list-presets)
--list-presets         List available presets and exit
```

### 2. Preset file format — TOML, one file per preset (name = filename)

Ship a generic example at `presets/example.toml`:

```toml
# Jenkins jobs to watch (paths as passed to --job)
jobs = ["team/pipelineA", "team/pipelineB"]
limit = 20
include_children = true
parallel = 8
interval = 30
verify_ssl = false

# Parameter filters (-f) and failed-stage filters (-s) as lists
filters = ["CLUSTER_TYPE=selfmanaged"]
failed_stages = ["Install Cluster", "Provision Cluster"]

json_file = "report.json"
csv_file = "report.csv"
```

Use `tomllib` (stdlib, Python ≥ 3.11 — already the script's requirement). No new
dependencies.

**Keys allowed in presets**: `jobs`, `limit`, `include_children`, `parallel`,
`interval`, `verify_ssl`, `filters`, `failed_stages`, `json_file`, `csv_file`.

**Keys rejected (with a clear error)**:
- `user`, `token`, `url` — credentials must stay in env vars / CLI, no secrets in
  files that might be committed
- `watch` — runtime mode choice; same preset must work for both one-shot and watch

### 3. Lookup order (first hit wins)

1. `$JENKINS_MONITOR_PRESETS_DIR` (if set)
2. `./presets/` (current working directory)
3. `~/.config/jenkins_monitor/presets/`

`--list-presets` prints each preset's name, source path, and a short summary
(e.g. which keys it sets); exits 0.

### 4. Merge semantics (agreed with user)

- **List options** (`jobs`, `filters`, `failed_stages`): **union** — preset values
  first, then CLI-provided values appended, deduplicated. So
  `--preset p -s "Extra Stage"` adds to the preset's stage list.
- **Scalar / flag options** (`limit`, `parallel`, `interval`, `include_children`,
  `verify_ssl`, `json_file`, `csv_file`): a flag **explicitly given on the CLI
  wins**; otherwise the preset value applies; otherwise the built-in default.
  Use click's parameter-source detection
  (`click.get_current_context().get_parameter_source(name) is ParameterSource.COMMANDLINE`)
  so a flag merely having a default value does not count as "given".
- Mapping to existing options: `verify_ssl = false` in the preset means the same
  as passing `--no-verify-ssl` on the CLI.

### 5. Validation & reporting

- Unknown TOML key → hard error listing the valid keys (typo protection)
- Wrong value type → hard error naming the key and the expected type
- Unknown preset name → error listing available presets and the search dirs
- Malformed TOML → error with the file path
- Intro / one-time banners show `Preset: <name>` (+ path) so it is always clear
  what is active (add to both `show_intro()` and the one-time mode header, like
  the existing `Parallel:` line)

### 6. Implementation notes

- Load and merge inside `main()` right after click parsing, before the job list
  normalization (`--job` values from the preset go through the same
  comma-splitting normalization as CLI/envvar values)
- Keep the preset loader in small testable functions:
  - `find_preset_file(name)` → path (search dirs in order)
  - `load_preset(path)` → dict (tomllib + key/type validation)
  - `merge_preset(...)` → applies the semantics above
- `--list-presets` should work without Jenkins credentials

### 7. Docs

- `README.md`: new "Presets" section (format, lookup order, merge rules, example),
  options-table entries, features bullet
- `docs/USAGE_EXAMPLES.md`: preset usage scenarios
- `presets/example.toml`: generic example, referenced from the docs

### 8. Tests (mocked, no Jenkins needed)

- TOML loading + key/type validation errors
- Lookup order incl. `JENKINS_MONITOR_PRESETS_DIR`
- Union merge for lists; CLI-override for scalars (use click's `CliRunner` and
  `ParameterSource`)
- `--list-presets` output
- Banner shows the active preset
- End-to-end: `get_all_builds` unchanged (preset only affects option parsing)

## Parked issue (do not lose it)

**rhoai-test-flow rows missing under active filters** — user confirmed the job
runs the install-cluster stage itself (no child jobs), yet with
`-f INSTALL_CLUSTER=true -f CLUSTER_TYPE=selfmanaged` + the `-s` stage filters,
watch mode reports "no builds matched the current filters". Suspects:

1. The `-f` parameter filters exclude it (flow job may not carry exactly
   `INSTALL_CLUSTER`/`CLUSTER_TYPE` params) — most likely
2. Failed-stage detection returns `[]` for this job type (wfapi absent for it,
   console parse finds nothing) → excluded by the `-s` filter

Next step when resuming: ask the user to run
`uv run jenkins_monitor.py --user bdattoma --no-verify-ssl --job devops/rhoai-test-flow --limit 10 -d`
(no filters, debug on) and check the `params=[...]` list in the debug output and
the wfapi/console stage lines for its FAILURE builds.

## Implementation notes (2026-12-04, as shipped on branch `feature/presets`)

The design was simplified during review — **presets are an exclusive configuration
source, there is no merge**:

- With `--preset`, the only accepted CLI flags are `--user`, `--token`, `--url`,
  `--json-file`, `--csv-file`, `--no-verify-ssl`, `--debug`, `-w/--watch` and
  `--save/--no-save`. Anything else exits with "incompatible set of user options".
  This also covers `--preset` + `--all-running` (rejected).
- `--json-file`/`--csv-file`: explicitly given CLI flag wins over the preset value
  (via `click.ParameterSource`); `--no-verify-ssl` forces verification off
  regardless of the preset's `verify_ssl` (one-directional: no positive CLI form).
- `status` was added as an allowed preset key (11 keys total).
- `jobs` is required and non-empty in a preset (no other source exists).
- Ambient `JENKINS_JOB` is ignored with a NOTE when a preset is active.
- `--list-presets` is implemented as an eager option with a callback (like
  `--help`) so it exits before the required `--user`/`--token` validation.
- Union-merge semantics from section 4 were **not** implemented (obsolete).
- Tests were deferred to the next refactor; manual smoke tests covered lookup
  order, all validation errors, flag exclusivity, and banner rendering.
