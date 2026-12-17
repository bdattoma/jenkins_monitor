# Jenkins Build Monitor

A unified CLI tool to monitor Jenkins job builds. Supports both one-time reports and continuous watch mode with optional parameter filtering and multi-job monitoring.

## Table of Contents

- [Features](#features)
- [Installation](#installation)
- [Quick Start](#quick-start)
- [Presets](#presets)
- [All Running Builds](#all-running-builds---all-running)
- [Command-Line Options](#command-line-options)
- [Performance Tuning](#performance-tuning)
- [Usage Examples](#usage-examples)
- [Output Examples](#output-examples)
- [File Outputs](#file-outputs-one-time-mode)
- [Tips](#tips)
- [Troubleshooting](#troubleshooting)
- [Watch Mode Visual Feedback](#watch-mode-visual-feedback)
- [Documentation](#-documentation)
- [Additional Documentation](#-additional-documentation)
- [Acknowledgments](#acknowledgments)
- [License](#license)

## Features

✨ **Two Modes**:
- **One-time mode**: Generate detailed reports with JSON/CSV export
- **Watch mode**: Continuous monitoring with auto-refresh and visual status indicators

🔍 **Multi-Job Monitoring**:
- Watch one or several jobs in a single terminal (`--job team/pipelineA --job team/pipelineB`)
- Builds from all jobs merged into one table, sorted newest-first, with a Job column
- A job that can't be fetched (bad path, no permission) is skipped with a warning while the rest keep being monitored

🔗 **Child Job Discovery**:
- `--include-children` also fetches builds triggered by each watched job's builds (e.g. deploy jobs triggered by a parent pipeline)
- Child builds are first-class rows: filters, failed-stage detection and watch-mode NEW markers apply to them
- Shown grouped under their parent build with a `Parent` column
- Human-retriggered child builds (rebuilds / replays) are found via their build causes even though no parent console ever logged them

🌍 **Server-Wide Running View**:
- `--all-running` reports every build currently running on the server, one row per build
- Each build's parent is taken from its own upstream cause when present (`Parent` column), no watched jobs needed
- Only parameter filters (`-f`) apply; incompatible options (`--job`, `-c`, `-s`, `--status`, `-l`) are rejected with an error

🔍 **Flexible Filtering**:
- Show all builds (default)
- Filter by any parameter (e.g., `DEPLOY_ENV=production`, `ENV=prod`)
- Filter by failed stage (e.g., `-s "Deploy Application"`) to see only builds failing at a specific pipeline stage
- Filter by status (e.g., `--status RUNNING`) to see only builds in a given state
- Multiple filters supported (AND logic within parameter filters, OR logic within stage filters)
- Includes **running/in-progress** builds, not just finished ones (stage-filtered views show only failed builds)

📁 **Presets**:
- Store the whole job configuration (jobs, filters, stage/status filters, parameter columns, limit, parallelism, ...) in a TOML file and select it by name: `--preset provisioning-failures --watch`
- Same preset works for both one-time and watch mode; credentials never live in preset files

🎨 **Color-coded output**:
- 🔴 RED = FAILURE
- 🟢 GREEN = SUCCESS  
- 🟡 YELLOW = UNSTABLE
- 🔵 BLUE = RUNNING (in progress)
- 🟣 PURPLE = ABORTED

📐 **Configurable parameter columns**:
- The table's fixed columns (`#`, `Job`, `Parent`, `Status`, `Failed Stage`, `Started`, `Duration`, `URL`) are always present; each job parameter you opt in with `--param-column PARAM` (or `param_columns` in a preset) adds an extra column named after the parameter
- No extra columns by default; missing values show `N/A`; CSV exports get one field per configured parameter

📊 **Comprehensive reporting**:
- Configurable parameter columns (any Jenkins build parameter)
- Failed pipeline stages (auto-detected)
- Build duration and timestamps
- Direct links to Jenkins builds
- Real-time status for running builds

🎬 **Visual Status Indicators** (Watch Mode):
- ↓ **Down arrow** while fetching data
- ✓ **Green checkmark** on successful refresh
- ✗ **Red X** on errors with details
- ↻ **Live countdown** timer between refreshes

## 📚 Documentation

- **[Changelog](CHANGELOG.md)** - Version history and migration guide

## Installation

### With uv

Requires [uv](https://docs.astral.sh/uv/) – the fast Python package installer and virtual environment manager.

```bash
# Install uv (if you haven't already)
curl -LsSf https://astral.sh/uv/install.sh | sh

# That's it – all dependencies are declared inline in jenkins_monitor.py
```

```bash
# Run with uv (auto-installs dependencies)
uv run jenkins_monitor.py
```

### With pip

```bash
# Install dependencies
pip install python-jenkins click

# Or install from requirements.txt
pip install -r requirements.txt
```

## Quick Start

### Setup Credentials

```bash
export JENKINS_USER="your_username"
export JENKINS_TOKEN="your_api_token"
export JENKINS_URL="jenkins_url"
```

Get your API token: Jenkins → User → Configure → API Token

### One-Time Report

```bash
# Default: last 10 builds of a job (all parameters)
python jenkins_monitor.py --job team/my-job

# Filter by parameter
python jenkins_monitor.py --job team/my-job -f DEPLOY_ENV=production

# Multiple filters (AND logic)
python jenkins_monitor.py --job team/my-job -f DEPLOY_ENV=production -f ENV=staging

# Only builds failing at a specific stage (case-insensitive substring match)
python jenkins_monitor.py --job team/my-job -s "Deploy Application"

# Combine parameter and stage filters
python jenkins_monitor.py --job team/my-job -f ENV=staging -s "Deploy Application"

# Check last 20 builds
python jenkins_monitor.py --job team/my-job --limit 20

# Check all builds
python jenkins_monitor.py --job team/my-job --limit 0

# Save to custom files
python jenkins_monitor.py --job team/my-job --json-file my_report.json --csv-file my_report.csv

# Don't save files
python jenkins_monitor.py --job team/my-job --no-save

# Enable debug mode for troubleshooting
python jenkins_monitor.py --job team/my-job --debug
```

### Watch Mode

```bash
# Default: refresh every 30 seconds (all builds)
python jenkins_monitor.py --job team/my-job --watch

# Watch with filters
python jenkins_monitor.py --job team/my-job --watch -f DEPLOY_ENV=production

# Watch only builds failing at a specific stage
python jenkins_monitor.py --job team/my-job --watch -s "Deploy Application"

# Watch multiple jobs at once
python jenkins_monitor.py --job team/pipelineA --job team/pipelineB --watch

# Include child jobs triggered by the watched jobs (e.g. parent -> child builds)
python jenkins_monitor.py --job team/parent-pipeline --include-children --watch

# Custom refresh interval (60 seconds)
python jenkins_monitor.py --job team/my-job --watch --interval 60

# Watch last 20 builds with filters
python jenkins_monitor.py --job team/my-job --watch --limit 20 -f DEPLOY_ENV=production

# Exit with Ctrl+C
```

### Watching Multiple Jobs

```bash
# Pass --job multiple times
python jenkins_monitor.py --job team/pipelineA --job team/pipelineB --watch

# Or via environment variable (comma-separated)
export JENKINS_JOB="team/pipelineA,team/pipelineB"
python jenkins_monitor.py --watch

# All filters and --limit apply to every job (--limit is per job)
python jenkins_monitor.py \
  --job team/pipelineA \
  --job team/pipelineB \
  -f ENV=staging \
  -s "Deploy Application" \
  --limit 20
```

Builds from all jobs are shown in a **single merged table** sorted newest-first, with a `Job`
column identifying the originating pipeline. Watch mode highlights new builds per job (build
numbers are only unique within a job). Jobs that cannot be fetched (bad path, no permission)
are skipped with a `⚠` warning line while the remaining jobs keep being monitored.

> Note: jobs are fetched concurrently (`--parallel`, default 4 concurrent requests). When
> watching many jobs on a busy server, lower `--parallel` or raise `--interval` if you see
> throttling or connection errors.

### Including Child Jobs

```bash
# Watch a parent job and everything it triggers
python jenkins_monitor.py --job team/parent-pipeline --include-children --watch

# Only child builds failing at the deploy application stage
python jenkins_monitor.py --job team/parent-pipeline -c -s "Deploy Application"

# Combined with parameter filters
python jenkins_monitor.py --job team/parent-pipeline --include-children \
  -f ENV=staging
```

With `--include-children` (short: `-c`), each fetched build's console output is parsed for
triggered builds (`Starting building: ...` / `Triggering a new build of ...` lines), and those
child builds are fetched too — **one level deep**. This works for pipeline `build` steps and
parameterized triggers, on any Jenkins without extra plugins.

Human-retriggered child builds (Rebuild plugin or replayed pipelines) never log such a line in
any parent's console — the parent already finished. Those are found by sweeping each child
job's recent build **causes** instead: a build is linked to the watched parent when its
`BuildUpstreamCause` points at a fetched parent build, or when its `RebuildCause` chains back
(via rebuild-of-rebuild) to an already-known child build.

Child builds are regular rows in the table:
- They carry a `Parent` column (e.g. `parent-pipeline #527`) and are grouped directly below
  their parent build
- Parameter filters (`-f`) and failed-stage filters (`-s`) apply to them like any other build —
  even when the parent itself is filtered out
- Failed-stage detection, watch-mode `NEW` markers, JSON/CSV export all include them

> Note: child discovery requires one console fetch per parent build, but these run in
> parallel (`--parallel`, default 4) and build details come from a single batched API
> call per job, so refreshes stay fast. Children of children are not followed (one
> level only).

## Presets

When the command line grows too long (many `--job`, `-f`, `-s`, tuning flags), store the
whole configuration in a **preset file** and select it by name:

```bash
uv run jenkins_monitor.py --preset provisioning-failures --watch
```

The preset name is the TOML filename without its extension. Files are looked up in
this order (first hit wins):

1. `$JENKINS_MONITOR_PRESETS_DIR` (if set)
2. `./presets/` (current working directory)
3. `~/.config/jenkins_monitor/presets/`

Use `--list-presets` to list available presets with their source path and the keys
they set (works without Jenkins credentials).

### Preset format

One file per preset, TOML ([`presets/example.toml`](presets/example.toml) in this
repository is a fully commented template):

```toml
jobs = ["team/pipelineA", "team/pipelineB"]   # required, non-empty
limit = 20
include_children = true
parallel = 8
interval = 30
verify_ssl = false

filters = ["ENV_TYPE=virtualmachine"]        # -f parameter filters (AND logic)
failed_stages = ["Provision Env"]           # -s stage filters (OR logic)
status = ["FAILURE"]                          # --status filters (OR logic)

param_columns = ["TEST_ENVIRONMENT", "ENV_TYPE"]  # extra table/CSV columns

json_file = "report.json"
csv_file = "report.csv"
```

Every key is optional except `jobs`. `verify_ssl = false` has the same effect as
passing `--no-verify-ssl`.

### Presets are the exclusive configuration source

When `--preset` is used, only these flags may appear on the command line:

- `--user`, `--token`, `--url` — credentials and connection (never presettable)
- `--json-file`, `--csv-file` — an explicitly given flag wins over the preset value
- `--no-verify-ssl` — forces verification off regardless of the preset's `verify_ssl`
- `--debug`, `-w/--watch`, `--save/--no-save` — runtime mode and output behavior

Any other flag (`--job`, `-f`, `-s`, `--status`, `-c`, `--all-running`, `-l`, `-p`,
`-i`) combined with `--preset` exits with an error. Ambient `JENKINS_JOB` from the
environment is ignored (with a note) when a preset provides the job list.

Unknown or mistyped keys, wrong value types, and malformed TOML are hard errors
naming the file and the offending key — as is storing `user`, `token`, `url` or
`watch` in a preset (credentials belong in env vars; the same preset must work for
both one-shot and watch mode).

## All Running Builds (`--all-running`)

```bash
# Everything currently running on the server
python jenkins_monitor.py --all-running

# Limited to your world, refreshed every 30 seconds
python jenkins_monitor.py --all-running -f ENV_TYPE=selfmanaged --watch
```

`--all-running` is a standalone mode that answers "what is running on this Jenkins
server right now?":

- Running builds come from a single Jenkins `/computer` API call, and their details
  (parameters, causes) from one batched call per distinct running job — fast even on
  busy servers
- Each row's `Parent` column is taken from the build's own upstream cause when
  present (a rebuilt/replayed run keeps the original upstream cause, so rebuilds
  report the true originating parent); builds started by hand show `Parent: -`
- Only `-f` parameter filters apply (e.g. `-f ENV_TYPE=selfmanaged` to cut the
  server-wide noise down to your jobs); every row is `RUNNING` by construction
- `--job`, `-c`, `-s`, `--status` and `-l` cannot be combined with it — the command
  exits with an error explaining why

## Command-Line Options

```
Options:
  --url TEXT           Jenkins server URL [env: JENKINS_URL]
  --job TEXT           Jenkins job path to monitor [env: JENKINS_JOB]
                       Can be used multiple times to watch several jobs at once
                       JENKINS_JOB also supports comma-separated job paths
                       Not needed with --all-running
  --user TEXT          Jenkins username (required) [env: JENKINS_USER]
  --token TEXT         Jenkins API token (required) [env: JENKINS_TOKEN]
  -l, --limit INTEGER  Number of builds to check (0 = all) [default: 10]
  -f, --filter TEXT    Filter builds by parameter (e.g., -f DEPLOY_ENV=production)
                       Can be used multiple times for multiple filters
                       If not specified, shows all builds
  -s, --failed-stage TEXT
                       Show only builds that failed at this stage
                       (case-insensitive substring match, e.g. -s "Deploy Application")
                       Can be used multiple times (OR logic)
  --status TEXT        Show only builds with this status (e.g., --status RUNNING)
                       One of: SUCCESS, FAILURE, UNSTABLE, ABORTED, RUNNING, UNKNOWN
                       Can be used multiple times or comma-separated (OR logic)
  --param-column TEXT  Show an extra table column (and CSV field) for this job
                       parameter, named after the parameter (e.g.
                       --param-column ENV_TYPE). Can be used multiple times;
                       no extra columns by default
  -c, --include-children
                       Also fetch builds triggered by each build of the watched
                       jobs (child jobs, one level deep). Filters apply to child
                       builds too
  --all-running         Report every build currently running on the server, one
                       row per build, with its parent taken from the build's
                       upstream cause when present. Standalone mode: cannot be
                       combined with --job, -c, -s, --status or -l; only -f
                       parameter filters apply
  -p, --parallel INTEGER
                       Number of concurrent Jenkins API requests (1 = sequential)
                       [default: 4]. Lower this if the server throttles or errors
  -w, --watch          Enable watch mode (continuous monitoring)
  -i, --interval INT   Watch mode refresh interval in seconds [default: 30]
  --no-verify-ssl      Disable SSL certificate verification
  --save/--no-save     Save results to JSON/CSV (one-time mode) [default: save]
  --json-file TEXT     JSON output filename [default: jenkins_builds_status.json]
  --csv-file TEXT      CSV output filename [default: jenkins_builds_status.csv]
  -d, --debug          Enable debug mode with verbose output (one-time mode)
  --preset TEXT        Load the whole job configuration from a preset file (TOML).
                       Exclusive source of configuration: only --user, --token,
                       --url, --json-file, --csv-file, --no-verify-ssl, --debug,
                       -w/--watch and --save/--no-save may be combined with it
  --list-presets       List available presets and exit
  --help               Show this message and exit
```

### Filter Examples

```bash
# Single filter
-f DEPLOY_ENV=production

# Multiple filters (all must match)
-f DEPLOY_ENV=production -f ENV=staging

# Any parameter name
-f ENV=production
-f REGION=us-east-1
-f CUSTOM_PARAM=value
```

### Failed Stage Filter Examples

```bash
# Only builds that failed at the deploy application stage
-s "Deploy Application"

# Substring matching (also matches "Deploy Application (EU)" etc.)
-s deploy

# Multiple stage filters (OR logic: matches either stage)
-s "Deploy Application" -s "Test"

# Combine with parameter filters (both must match)
-f ENV=staging -s "Deploy Application"
```

Stage names are matched as **case-insensitive substrings**. Successful, running,
and aborted builds never have failed stages, so they are excluded when a stage
filter is active.

### Status Filter Examples

```bash
# Only running builds (great with watch mode)
--status RUNNING

# Multiple statuses (OR logic: matches either)
--status RUNNING,UNSTABLE

# Only failures
--status FAILURE

# Combine with parameter filters (both must match)
-f ENV=staging --status RUNNING
```

Statuses match the reported state; in-progress builds are `RUNNING` even when
the pipeline has already set a preliminary result mid-run. Note that `-s` stage
filters only match finished `FAILURE` builds, so combining `-s` with
`--status RUNNING` yields no results.

## Performance Tuning

```bash
# Default: 4 concurrent Jenkins API requests (jobs, build details,
# failed stages, child discovery all fetched in parallel)
python jenkins_monitor.py --job myjobs/matrix-run -c --watch

# More aggressive (busy Jenkins servers may throttle - watch for errors)
python jenkins_monitor.py --job myjobs/matrix-run -c --watch --parallel 8

# Fully sequential (gentlest, like the old behavior)
python jenkins_monitor.py --job myjobs/matrix-run -c --watch --parallel 1
```

Build details are fetched in a **single batched API call per job** (one request instead of
one per build), and everything else runs on a shared thread pool whose connections persist
across watch refreshes.

## Usage Examples

### Basic One-Time Report

```bash
# All builds (no filtering)
python jenkins_monitor.py --user=myuser --token=mytoken --job team/my-job

# Filter by parameter
python jenkins_monitor.py --user=myuser --token=mytoken --job team/my-job -f DEPLOY_ENV=production

# Multiple filters
python jenkins_monitor.py --user=myuser --token=mytoken --job team/my-job \
  -f DEPLOY_ENV=production \
  -f ENV=staging
```

### Watch Mode Examples

```bash
# Watch all builds
python jenkins_monitor.py --user=myuser --token=mytoken --job team/my-job --watch

# Watch filtered builds
python jenkins_monitor.py --user=myuser --token=mytoken --job team/my-job --watch \
  -f DEPLOY_ENV=production

# Custom settings
python jenkins_monitor.py --user=myuser --token=mytoken \
  --job team/my-job \
  --watch \
  --interval=15 \
  --limit=30 \
  -f DEPLOY_ENV=production
```

### Using Environment Variables

```bash
# Set once
export JENKINS_USER=myuser
export JENKINS_TOKEN=mytoken
export JENKINS_URL=https://jenkins.example.com
export JENKINS_JOB=my-team/my-job

# Run with defaults (all builds)
python jenkins_monitor.py

# With filters
python jenkins_monitor.py -f DEPLOY_ENV=production

# Enable watch mode
python jenkins_monitor.py --watch

# Multiple jobs via env var (comma-separated)
export JENKINS_JOB="my-team/pipelineA,my-team/pipelineB"
python jenkins_monitor.py --watch
```

### Advanced Filtering

```bash
# Find all production deployment builds
python jenkins_monitor.py \
  --job team/my-job \
  -f DEPLOY_ENV=production \
  -f ENV=production \
  --limit 50

# Watch builds in a specific region
python jenkins_monitor.py --watch \
  --job team/my-job \
  -f ENV=prod \
  -f REGION=us-east-1
```

### Filtering by Failed Stage

```bash
# Only builds failing at the deploy application stage
python jenkins_monitor.py --job team/my-job -s "Deploy Application"

# Staging builds failing at the deploy application stage, last 50 builds
python jenkins_monitor.py \
  --job team/my-job \
  -f ENV=staging \
  -s "Deploy Application" \
  --limit 50

# Watch mode: only failures at the deploy application stage
python jenkins_monitor.py --watch --job team/my-job -s "Deploy Application"
```

### Disable SSL Verification (Self-Signed Certs)

```bash
python jenkins_monitor.py --user=myuser --token=mytoken --job team/my-job --no-verify-ssl
```

### Different Jenkins Job

```bash
python jenkins_monitor.py \
  --user=myuser \
  --token=mytoken \
  --job=team/project/pipeline
```

## Output Examples

### One-Time Mode

Example run with two extra parameter columns (`--param-column DEPLOY_ENV --param-column REGION`):

```
Connected to Jenkins 2.528.1
Authenticated as: John Smith
Jobs (2):
  - team/my-test-job
  - team/other-job
Configuration: Checking last 10 builds per job (use --limit=0 for all builds)
Child Jobs: Included (builds triggered by the watched jobs)
Filters: DEPLOY_ENV=production
====================================================================================================

#        Job                 Parent               Status       DEPLOY_ENV            REGION               Failed Stage                   Started              Duration     URL
------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------
12141    my-test-job         -                    RUNNING      staging              us-east-1            -                              2026-04-22 15:30:33  N/A          https://jenkins.example.com/job/team/job/my-test-job/12141/
12140    my-test-job         -                    SUCCESS      Cloud-A              us-east-1            -                              2026-04-22 15:29:58  2145.32s     https://jenkins.example.com/job/team/job/my-test-job/12140/
12138    my-test-job         -                    FAILURE      staging              us-east-1            Build, Test...                2026-04-22 15:02:09  399.86s      https://jenkins.example.com/job/team/job/my-test-job/12138/
42       deploy-service      my-test-job #12138   FAILURE      staging              us-east-1            Deploy Application             2026-04-22 15:05:00  288.12s      https://jenkins.example.com/job/team/job/deploy-service/42/
12127    other-job           -                    SUCCESS      Managed-Cloud        eu-west-1            -                              2026-04-22 12:08:11  2224.94s     https://jenkins.example.com/job/team/job/other-job/12127/

====================================================================================================
Summary:
  FAILURE: 1
  RUNNING: 1
  SUCCESS: 8
  Total: 10

====================================================================================================
FAILED BUILDS DETAILS:
------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------

Build #12138
  Job: team/my-test-job
  URL: https://jenkins.example.com/job/team/job/my-test-job/12138/
  Failed Stage(s): Build, Test, Package
  DEPLOY_ENV: staging
  REGION: us-east-1
  Started: 2026-04-22 15:02:09
  Duration: 399.86s

Build #42
  Job: team/deploy-service
  Parent Build: team/my-test-job #12138
  URL: https://jenkins.example.com/job/team/job/deploy-service/42/
  Failed Stage(s): Deploy Application
  DEPLOY_ENV: staging
  REGION: us-east-1
  Started: 2026-04-22 15:05:00
  Duration: 288.12s

Results saved to: jenkins_builds_DEPLOY_ENV.json
Results saved to CSV: jenkins_builds_DEPLOY_ENV.csv
```

### Watch Mode

```
JENKINS BUILD MONITOR - WATCH MODE
Jenkins: 2.528.1
User: John Smith
Jobs (2):
  - team/my-test-job
  - team/other-job
Showing: Last 10 builds per job
Child Jobs: Included (builds triggered by the watched jobs)
Filters: DEPLOY_ENV=production
Refresh interval: 30 seconds

Press Ctrl+C to exit

Last updated: 2026-04-22 14:30:45 | Iteration: 5
====================================================================================================================================================================================

NEW  #        Job                 Parent               Status       DEPLOY_ENV            REGION               Failed Stage                   Started              Duration     URL
NEW  12141    my-test-job         -                    RUNNING      staging              us-east-1            -                              2026-04-22 15:30:33  N/A          https://jenkins.example.com/job/team/job/my-test-job/12141/
     12140    my-test-job         -                    SUCCESS      Cloud-A              us-east-1            -                              2026-04-22 15:29:58  2145.32s     https://jenkins.example.com/job/team/job/my-test-job/12140/
     12138    my-test-job         -                    FAILURE      staging              us-east-1            Build, Test...                2026-04-22 15:02:09  399.86s      https://jenkins.example.com/job/team/job/my-test-job/12138/
     42       deploy-service      my-test-job #12138   FAILURE      staging              us-east-1            Deploy Application             2026-04-22 15:05:00  288.12s      https://jenkins.example.com/job/team/job/deploy-service/42/
     12127    other-job           -                    SUCCESS      Managed-Cloud        eu-west-1            -                              2026-04-22 12:08:11  2224.94s     https://jenkins.example.com/job/team/job/other-job/12127/

====================================================================================================================================================================================
Summary: FAILURE: 1 | RUNNING: 1 | SUCCESS: 8 | Total: 10
New builds since last check: 1

Refreshing in 30 seconds... (Press Ctrl+C to exit)
```

## File Outputs (One-Time Mode)

### JSON Format
```json
[
  {
    "job": "team/my-test-job",
    "job_display": "my-test-job",
    "parent_job": null,
    "parent_number": null,
    "number": 12138,
    "status": "FAILURE",
    "building": false,
    "timestamp": 1745503329000,
    "duration": 399860,
    "url": "https://jenkins.example.com/job/team/job/my-test-job/12138/",
    "parameters": {
      "DEPLOY_ENV": "production",
      "ENV": "staging",
      "REGION": "us-east-1"
    },
    "failed_stages": ["Build", "Test", "Package"]
  },
  {
    "job": "team/deploy-service",
    "job_display": "deploy-service",
    "parent_job": "team/my-test-job",
    "parent_number": 12138,
    "number": 42,
    "status": "FAILURE",
    "building": false,
    "timestamp": 1745503500000,
    "duration": 288120,
    "url": "https://jenkins.example.com/job/team/job/deploy-service/42/",
    "parameters": {
      "ENV": "staging",
      "REGION": "us-east-1"
    },
    "failed_stages": ["Deploy Application"]
  }
]
```

### CSV Format
Includes columns: job, parent_job, parent_number, number, status, building, timestamp, started_datetime, duration_seconds, url, one column per configured parameter column (`--param-column`), failed_stages, and all other job parameters.

## Tips

- **First run**: Use one-time mode without filters to see all builds
- **Active monitoring**: Use watch mode during deployments to see builds complete in real-time
- **Running builds**: Builds show as `RUNNING` (blue) until they complete
- **Filter strategically**: Use `-f` to focus on specific builds (e.g., only production deployments)
- **Filter by failed stage**: Use `-s "Stage Name"` to see only builds failing at a specific pipeline stage (case-insensitive substring match)
- **Status filter**: Use `--status RUNNING --watch` to keep an eye on what's currently in flight
- **Multiple filters**: Combine filters for precise queries (filters use AND logic)
- **Long history**: Increase `--limit` to see more builds
- **Fast refresh**: Set `--interval 10` for rapid updates during active development
- **All builds**: Use `--limit 0` (may be slow for large job histories)
- **Multiple jobs**: Pass `--job` multiple times (or comma-separated via `JENKINS_JOB`) to watch several pipelines in one terminal; `--limit` applies per job
- **Child jobs**: Add `--include-children` to also see builds triggered by the watched jobs (e.g. deploy runs triggered by a parent job), grouped under their parent
- **Performance**: Build details are fetched in one batched API call per job and remaining requests (stages, consoles, children) run in parallel (`--parallel`, default 4 concurrent requests); lower it if Jenkins throttles or errors out
- **Debug mode**: Use `--debug` to see detailed diagnostic output including build parameters, API responses, and error traces

## Troubleshooting

### Authentication Fails
- Verify username and token are correct
- Generate a new API token from Jenkins
- Check you have permission to access the job

### SSL Certificate Errors
- Use `--no-verify-ssl` for self-signed certificates
- Or set `JENKINS_SSL_VERIFY=false` environment variable

### No Builds Found
- If using filters: Try removing filters to see all builds
- Verify the job path is correct (e.g., `team/project/job`)
- Check filter parameter names match exactly (case-sensitive)
- Increase `--limit` to check more builds

### One of the Jobs Fails to Fetch
- The job is skipped with a `⚠` warning line; the remaining jobs keep being monitored
- Verify the job path is correct and you have permission to access it
- Fix the path (or remove that `--job`) and the warning disappears on the next refresh

### Child Jobs Not Detected
- Child discovery parses the parent build's console for `Starting building: ...` / `Triggering a new build of ...` lines — check the parent build's console in Jenkins to confirm those lines exist
- Human-retriggered builds (rebuilds / replays) don't appear in any parent console; they are found via their build causes (upstream cause / rebuild chain) instead, by sweeping the last 50 builds of each discovered child job
- A completely fresh manual run ("Build with Parameters", no rebuild) has **no causal link** to any parent — it is genuinely nobody's child. Watch that job directly (e.g. `--job rhoai/autotrigger-smoke`) to capture it
- Jobs started in ways that don't log these lines (e.g. external schedulers, webhooks) are not discovered
- Children of children are not followed (one level only)
- Run with `--debug` to see which child builds were found

### Running Builds

Running builds are **automatically included** and show:
- Status: `RUNNING` (displayed in blue)
- Duration: `N/A` (no duration while running)
- Building: `true` in JSON output

In watch mode, you'll see builds transition from `RUNNING` to their final status (`SUCCESS`, `FAILURE`, etc.)

### Failed Stage Not Detected
- Check if wfapi plugin is installed on Jenkins
- Verify you have permission to access build details
- Stage names may not be available for all job types
- Stages that swallow errors (e.g. a `catchError` step that leaves the stage reported as successful) are still detected via their inner flow nodes, matching what the Jenkins Pipeline Overview shows

## Watch Mode Visual Feedback

Watch mode includes dynamic status indicators to provide real-time feedback:

### Status Icons

| Icon | Meaning | Color |
|------|---------|-------|
| ↓ | Fetching data | Cyan |
| ✓ | Refresh successful | Green |
| ✗ | Refresh failed | Red |
| ↻ | Countdown to next refresh | Cyan |

### Example Display

```
Last updated: 2026-04-22 14:30:45 | Iteration: 5 | ✓ Last refresh successful
============================================================================================
NEW  #        Status       DEPLOY_ENV            REGION
     12135    RUNNING      staging              kubernetes-aws

⠋ Next refresh in 25 seconds... (Press Ctrl+C to exit)
```

### Error Handling

If a refresh fails, the previous data is retained and an error indicator appears:

```
Last updated: 2026-04-22 14:31:45 | Iteration: 6 | ✗ Refresh failed: Connection timeout
```

The tool automatically retries on the next refresh interval.

## 📖 Additional Documentation

- **[CHANGELOG.md](CHANGELOG.md)** - Version history and migration guide
- **README.md** - This file (overview and quick start)

## Acknowledgments

This project was developed with the assistance of Claude Code (Sonnet 4.5)

## License

MIT
