# Jenkins Monitor - Usage Examples

Practical scenarios and recipes for everyday monitoring work. This is a cookbook,
not a reference: for option documentation, filters, watch mode, presets, tips and
troubleshooting see the [README](../README.md); for watch mode details see the
[Watch Mode Guide](WATCH_MODE_GUIDE.md).

> Commands that grow long (several jobs, filters, stage lists) are good candidates
> for a [preset](../README.md#presets): store the configuration once in a TOML file
> and run it with `--preset <name>`.

## Performance Tuning

```bash
# Default: 4 concurrent Jenkins API requests (jobs, build details,
# failed stages, child discovery all fetched in parallel)
uv run jenkins_monitor.py --job devops/test_matrix_run -c --watch

# More aggressive (busy Jenkins servers may throttle - watch for errors)
uv run jenkins_monitor.py --job devops/test_matrix_run -c --watch --parallel 8

# Fully sequential (gentlest, like the old behavior)
uv run jenkins_monitor.py --job devops/test_matrix_run -c --watch --parallel 1
```

Build details are fetched in a **single batched API call per job** (one request instead of
one per build), and everything else runs on a shared thread pool whose connections persist
across watch refreshes.

## Running vs Finished Builds

The script shows **ALL** build states including:
- ✅ **SUCCESS** - Build completed successfully
- ❌ **FAILURE** - Build failed
- ⚠️ **UNSTABLE** - Build has test failures
- 🔵 **RUNNING** - Build is currently in progress
- ⏸️ **ABORTED** - Build was cancelled

In watch mode you'll see builds transition from `RUNNING` (blue, duration shows
"N/A") to `SUCCESS` (green) or `FAILURE` (red):

```bash
# Fast refresh to catch builds as they finish
uv run jenkins_monitor.py --job team/my-job --watch --interval 10
```

## Practical Scenarios

### Scenario 1: Daily Report of Production Deployments

```bash
# Get all builds from today that deployed to production
uv run jenkins_monitor.py \
  --job team/my-job \
  -f DEPLOY_ENV=production \
  --limit 50 \
  --json-file daily_deployments.json
```

### Scenario 2: Monitor Active Deployments

```bash
# Watch running and recent builds (refreshes every 10 seconds)
uv run jenkins_monitor.py --job team/my-job --watch --interval 10 --limit 15
```

### Scenario 3: Debug Failures in Specific Environment

```bash
# One-time report of production builds
uv run jenkins_monitor.py \
  --job team/my-job \
  -f ENV=prod \
  -f DEPLOY_ENV=production \
  --limit 30
```

### Scenario 4: Track All Pipeline Activity

```bash
# Watch all builds (no filters) with fast refresh
uv run jenkins_monitor.py --job team/my-job --watch --interval 5 --limit 25
```

### Scenario 5: Export Data for Analysis

```bash
# Get comprehensive dataset
uv run jenkins_monitor.py \
  --job team/my-job \
  --limit 100 \
  --csv-file weekly_report.csv \
  --json-file weekly_report.json
```

### Scenario 6: Debug Stage Failures

```bash
# See only builds that failed at the deploy application stage
uv run jenkins_monitor.py \
  --job team/my-job \
  -s "Deploy Application" \
  --limit 50 \
  --csv-file stage_failures.csv

# Watch live for new failures at that stage
uv run jenkins_monitor.py --job team/my-job --watch -s "Deploy Application"
```

### Scenario 7: Monitor Child Jobs Triggered by a Parent Job

```bash
# Watch the parent job and every child job it triggers,
# showing only children that failed at the deploy application stage
uv run jenkins_monitor.py \
  --job team/parent-pipeline \
  --include-children \
  -s "Deploy Application" \
  --watch

# Same, exported for offline analysis
uv run jenkins_monitor.py \
  --job team/parent-pipeline \
  -c \
  --limit 30 \
  --csv-file child_builds.csv \
  --json-file child_builds.json
```

### Scenario 8: Monitor Failures Across a Fleet of Pipelines

The typical "everything that fails to install a cluster" watch — instead of a
very long command line, store it once as a preset
(`~/.config/jenkins_monitor/presets/install-cluster-failures.toml`):

```toml
jobs = ["devops/rhoai-test-flow", "devops/nightly-autotrigger", "devops/test_matrix_run"]
limit = 20
include_children = true
parallel = 8
interval = 30
verify_ssl = false

filters = ["CLUSTER_TYPE=selfmanaged"]
failed_stages = [
    "Install new cluster",
    "Install Cluster",
    "Provision Cluster",
]
```

```bash
# One command, in watch mode or one-shot
uv run jenkins_monitor.py --preset install-cluster-failures --watch
uv run jenkins_monitor.py --preset install-cluster-failures
```
