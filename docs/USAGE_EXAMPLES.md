# Jenkins Monitor - Usage Examples

## Quick Reference

```bash
# Set credentials once
export JENKINS_USER="your_username"
export JENKINS_TOKEN="your_api_token"
```

## Basic Usage

### Show All Builds (No Filtering)

```bash
# Last 10 builds, any parameters
python jenkins_monitor.py --job team/my-job

# Last 20 builds, any parameters
python jenkins_monitor.py --job team/my-job --limit 20

# All builds
python jenkins_monitor.py --job team/my-job --limit 0
```

### Filter by Single Parameter

```bash
# Only builds with DEPLOY_ENV=production
python jenkins_monitor.py --job team/my-job -f DEPLOY_ENV=production

# Only builds with specific environment
python jenkins_monitor.py --job team/my-job -f ENV=staging

# Only builds with specific region
python jenkins_monitor.py --job team/my-job -f REGION=us-east-1
```

### Filter by Multiple Parameters

```bash
# Builds with DEPLOY_ENV=production AND ENV=staging
python jenkins_monitor.py --job team/my-job -f DEPLOY_ENV=production -f ENV=staging

# Three filters
python jenkins_monitor.py --job team/my-job \
  -f DEPLOY_ENV=production \
  -f ENV=prod \
  -f REGION=us-east-1
```

### Filter by Failed Stage

```bash
# Only builds that failed at the deploy application stage
python jenkins_monitor.py --job team/my-job -s "Deploy Application"

# Case-insensitive substring matching
python jenkins_monitor.py --job team/my-job -s "deploy application"

# Multiple stage filters (OR logic: matches either stage)
python jenkins_monitor.py --job team/my-job -s "Deploy Application" -s "Test"

# Combine with parameter filters (all must match)
python jenkins_monitor.py --job team/my-job -f ENV=staging -s "Deploy Application"
```

> Stage names are matched as case-insensitive substrings. Since only failed
> builds have failed stages, successful/running builds are excluded when a
> stage filter is active.

### Filter by Status

```bash
# Only running builds
python jenkins_monitor.py --job team/my-job --status RUNNING

# Watch what's currently in flight
python jenkins_monitor.py --job team/my-job --watch --status RUNNING

# Multiple statuses (OR logic)
python jenkins_monitor.py --job team/my-job --status RUNNING,UNSTABLE

# Only failed builds
python jenkins_monitor.py --job team/my-job --status FAILURE
```

## Watch Mode Examples

### Watch All Builds

```bash
# Watch mode showing all builds (refresh every 30 seconds)
python jenkins_monitor.py --job team/my-job --watch

# Custom refresh interval (60 seconds)
python jenkins_monitor.py --job team/my-job --watch --interval 60

# Watch last 20 builds
python jenkins_monitor.py --job team/my-job --watch --limit 20
```

### Watch Multiple Jobs

```bash
# Watch two jobs in a single terminal
python jenkins_monitor.py --job team/pipelineA --job team/pipelineB --watch

# Or via environment variable (comma-separated)
export JENKINS_JOB="team/pipelineA,team/pipelineB"
python jenkins_monitor.py --watch

# Three jobs with filters applied to all of them
python jenkins_monitor.py --watch \
  --job team/pipelineA \
  --job team/pipelineB \
  --job team/pipelineC \
  -f ENV=staging \
  --limit 15
```

Builds from all jobs are merged into one table sorted newest-first, with a `Job` column.
`--limit` applies **per job**. A job that cannot be fetched is skipped with a `⚠` warning
while the others keep being monitored.

### Watch Child Jobs (Triggered Builds)

```bash
# Watch a parent job and everything it triggers (one level deep)
python jenkins_monitor.py --job team/parent-pipeline --include-children --watch

# Only child builds failing at the deploy application stage
python jenkins_monitor.py --job team/parent-pipeline -c -s "Deploy Application"

# Child builds with parameter filters applied
python jenkins_monitor.py --job team/parent-pipeline --include-children \
  -f ENV=staging
```

Child builds appear as regular rows grouped under their parent, with a `Parent` column
(e.g. `parent-pipeline #527`). Filters apply to children even when the parent itself is
filtered out. See the README for details and limitations.

## All Running Builds

```bash
# Everything currently running on the server, one row per build
python jenkins_monitor.py --all-running

# Limited to your jobs, refreshed every 30 seconds
python jenkins_monitor.py --all-running -f CLUSTER_TYPE=selfmanaged --watch

# One-time report exported to JSON/CSV
python jenkins_monitor.py --all-running -f CLUSTER_TYPE=selfmanaged
```

`--all-running` answers "what is running on this Jenkins server right now?" without
watching any specific job. Each row's `Parent` column comes from the build's own
upstream cause (rebuilds/replays keep the original one, so they report the true
originating parent); manually started builds show `Parent: -`.

Only `-f` parameter filters apply in this mode. Combining it with `--job`, `-c`,
`-s`, `--status` or `-l` exits with an error — every row is a currently running
build, so history/child/status options have no meaning here.

## Performance Tuning

```bash
# Default: 4 concurrent Jenkins API requests (jobs, build details,
# failed stages, child discovery all fetched in parallel)
python jenkins_monitor.py --job devops/test_matrix_run -c --watch

# More aggressive (busy Jenkins servers may throttle - watch for errors)
python jenkins_monitor.py --job devops/test_matrix_run -c --watch --parallel 8

# Fully sequential (gentlest, like the old behavior)
python jenkins_monitor.py --job devops/test_matrix_run -c --watch --parallel 1
```

Build details are fetched in a **single batched API call per job** (one request instead of
one per build), and everything else runs on a shared thread pool whose connections persist
across watch refreshes.

### Watch Filtered Builds

```bash
# Watch only builds with DEPLOY_ENV=production
python jenkins_monitor.py --job team/my-job --watch -f DEPLOY_ENV=production

# Watch filtered builds with custom interval
python jenkins_monitor.py --job team/my-job --watch --interval 15 -f DEPLOY_ENV=production

# Watch multiple filters
python jenkins_monitor.py --job team/my-job --watch \
  -f DEPLOY_ENV=production \
  -f ENV=staging \
  --limit 30

# Watch only builds failing at a specific stage
python jenkins_monitor.py --job team/my-job --watch -s "Deploy Application"
```

## Presets

Store a long configuration once in a TOML file and select it by name. The preset
name is the filename without `.toml`; files are searched in
`$JENKINS_MONITOR_PRESETS_DIR`, `./presets/` and `~/.config/jenkins_monitor/presets/`
(first hit wins). See [`presets/example.toml`](../presets/example.toml) for a
fully commented template.

```bash
# List available presets (no credentials needed)
python jenkins_monitor.py --list-presets

# Run a preset one-shot
python jenkins_monitor.py --preset install-cluster-failures

# Same preset in watch mode
python jenkins_monitor.py --preset install-cluster-failures --watch
```

Example preset (`~/.config/jenkins_monitor/presets/install-cluster-failures.toml`):

```toml
jobs = ["devops/test_matrix_run", "devops/rhoai-test-flow"]
limit = 20
include_children = true
parallel = 8
interval = 30
verify_ssl = false

filters = ["CLUSTER_TYPE=selfmanaged"]
failed_stages = ["Install Cluster", "Provision Cluster"]
status = ["FAILURE"]

json_file = "failed_install_jobs.json"
csv_file = "failed_install_jobs.csv"
```

A preset is the **exclusive** source of configuration — with `--preset` only
`--user`, `--token`, `--url`, `--json-file`, `--csv-file`, `--no-verify-ssl`,
`--debug`, `-w/--watch` and `--save/--no-save` may appear on the command line:

```bash
# Override just the output files for this run
python jenkins_monitor.py --preset install-cluster-failures \
  --json-file today.json --csv-file today.csv

# Force SSL verification off for this run
python jenkins_monitor.py --preset install-cluster-failures --no-verify-ssl --watch
```

Credentials (`user`, `token`, `url`) and `watch` are deliberately rejected inside
preset files: credentials stay in env vars, and the same preset must work for
both one-shot and watch mode.

## Running vs Finished Builds

The script shows **ALL** build states including:
- ✅ **SUCCESS** - Build completed successfully
- ❌ **FAILURE** - Build failed
- ⚠️ **UNSTABLE** - Build has test failures
- 🔵 **RUNNING** - Build is currently in progress
- ⏸️ **ABORTED** - Build was cancelled

### Example: Monitor Running Builds

```bash
# Watch mode is great for seeing builds in progress
python jenkins_monitor.py --job team/my-job --watch --interval 10
```

You'll see builds transition from:
- `RUNNING` (blue, duration shows "N/A")
- → `SUCCESS` (green) or `FAILURE` (red)

## Advanced Examples

### Different Jenkins Server/Job

```bash
# Override defaults
python jenkins_monitor.py \
  --url https://jenkins.example.com \
  --job team/project/pipeline \
  --user myuser \
  --token mytoken
```

### Self-Signed SSL Certificates

```bash
# Disable SSL verification
python jenkins_monitor.py --job team/my-job --no-verify-ssl
```

### File Output Control

```bash
# Don't save files (one-time mode only)
python jenkins_monitor.py --job team/my-job --no-save

# Custom filenames
python jenkins_monitor.py \
  --job team/my-job \
  --json-file my_report.json \
  --csv-file my_report.csv
```

### Complex Filtering

```bash
# Find all failed builds with DEPLOY_ENV=production
python jenkins_monitor.py \
  --job team/my-job \
  -f DEPLOY_ENV=production \
  --limit 50 \
  | grep FAILURE

# Watch only production environment builds
python jenkins_monitor.py --job team/my-job --watch \
  -f ENV=production \
  -f DEPLOY_ENV=production

# Find all builds failing at the deploy application stage
python jenkins_monitor.py \
  --job team/my-job \
  -s "Deploy Application" \
  --limit 50
```

## Practical Scenarios

### Scenario 1: Daily Report of Production Deployments

```bash
# Get all builds from today that deployed to production
python jenkins_monitor.py \
  --job team/my-job \
  -f DEPLOY_ENV=production \
  --limit 50 \
  --json-file daily_deployments.json
```

### Scenario 2: Monitor Active Deployments

```bash
# Watch running and recent builds (refreshes every 10 seconds)
python jenkins_monitor.py --job team/my-job --watch --interval 10 --limit 15
```

### Scenario 3: Debug Failures in Specific Environment

```bash
# One-time report of production builds
python jenkins_monitor.py \
  --job team/my-job \
  -f ENV=prod \
  -f DEPLOY_ENV=production \
  --limit 30
```

### Scenario 4: Track All Pipeline Activity

```bash
# Watch all builds (no filters) with fast refresh
python jenkins_monitor.py --job team/my-job --watch --interval 5 --limit 25
```

### Scenario 5: Export Data for Analysis

```bash
# Get comprehensive dataset
python jenkins_monitor.py \
  --job team/my-job \
  --limit 100 \
  --csv-file weekly_report.csv \
  --json-file weekly_report.json
```

### Scenario 6: Debug Stage Failures

```bash
# See only builds that failed at the deploy application stage
python jenkins_monitor.py \
  --job team/my-job \
  -s "Deploy Application" \
  --limit 50 \
  --csv-file stage_failures.csv

# Watch live for new failures at that stage
python jenkins_monitor.py --job team/my-job --watch -s "Deploy Application"
```

### Scenario 7: Monitor Child Jobs Triggered by a Parent Job

```bash
# Watch the parent job and every child job it triggers,
# showing only children that failed at the deploy application stage
python jenkins_monitor.py \
  --job team/parent-pipeline \
  --include-children \
  -s "Deploy Application" \
  --watch

# Same, exported for offline analysis
python jenkins_monitor.py \
  --job team/parent-pipeline \
  -c \
  --limit 30 \
  --csv-file child_builds.csv \
  --json-file child_builds.json
```

## Tips

### 💡 When to Use Filters

- **Use filters** when you want specific builds (e.g., only production deployments)
- **No filters** when you want to see all pipeline activity
- **Multiple filters** act as AND conditions (all must match)

### 💡 When to Use Watch Mode

- During active development/deployment
- When monitoring CI/CD pipeline
- To catch builds as they complete
- Real-time failure detection

### 💡 When to Use One-Time Mode

- Generating reports
- Exporting data for analysis
- Quick status check
- Scripting/automation

### 💡 Refresh Intervals

- **5-10 seconds**: Very active monitoring
- **30 seconds**: Default, good balance
- **60+ seconds**: Light monitoring

### 💡 Build Limits

- **10 builds**: Quick overview (default)
- **20-50 builds**: Recent history
- **100+ builds**: Comprehensive analysis
- **0 (all)**: Full history (may be slow)

## Environment Variables

```bash
# Set once in your shell profile (~/.bashrc, ~/.zshrc)
export JENKINS_USER="your_username"
export JENKINS_TOKEN="your_api_token"
export JENKINS_URL="https://jenkins.example.com"
export JENKINS_JOB="team/project/pipeline"

# Then simply run
python jenkins_monitor.py
python jenkins_monitor.py --watch
python jenkins_monitor.py -f DEPLOY_ENV=production

# Multiple jobs: comma-separated
export JENKINS_JOB="team/pipelineA,team/pipelineB"
python jenkins_monitor.py --watch
```

## Keyboard Shortcuts

- **Ctrl+C**: Exit watch mode or cancel one-time report
- **Ctrl+Z**: Pause (can resume with `fg`)

## Common Issues

### No Builds Match Filters

```bash
# Check what filters are active
python jenkins_monitor.py --job team/my-job -f DEPLOY_ENV=production --limit 5

# Remove filters to see all builds
python jenkins_monitor.py --job team/my-job --limit 5
```

### Build Still Running

Running builds show:
- Status: `RUNNING` (blue)
- Duration: `N/A`
- Automatically updates in watch mode when completed

### Too Many Builds

```bash
# Reduce limit for faster results
python jenkins_monitor.py --job team/my-job --limit 10
```
