#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "python-jenkins>=1.8",
#   "click>=8.1",
# ]
# ///
"""
Jenkins Build Monitor - Unified script with one-time and watch modes
"""

import jenkins
import requests
import json
import os
import urllib3
import re
import time
import sys
import csv
import click
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

# Disable SSL warnings when SSL verification is disabled
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ANSI color codes for terminal output
class Colors:
    RED = '\033[91m'
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    BLUE = '\033[94m'
    MAGENTA = '\033[95m'
    CYAN = '\033[96m'
    BOLD = '\033[1m'
    UNDERLINE = '\033[4m'
    RESET = '\033[0m'


# Status icons
class Icons:
    SPINNER = ['⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏']
    SUCCESS = '✓'
    ERROR = '✗'
    WARNING = '⚠'
    REFRESH = '↻'
    FETCHING = '↓'  # Down arrow for fetching data


class RefreshStatus:
    """Manages refresh status display with icons"""
    def __init__(self):
        self.spinner_index = 0
        self.status = 'idle'  # idle, refreshing, success, error
        self.last_refresh_time = None
        self.error_message = None

    def start_refresh(self):
        """Start a refresh operation"""
        self.status = 'refreshing'
        self.error_message = None

    def complete_success(self):
        """Mark refresh as successful"""
        self.status = 'success'
        self.last_refresh_time = datetime.now()

    def complete_error(self, error_msg):
        """Mark refresh as failed"""
        self.status = 'error'
        self.error_message = error_msg
        self.last_refresh_time = datetime.now()

    def get_spinner_frame(self):
        """Get next spinner frame"""
        frame = Icons.SPINNER[self.spinner_index]
        self.spinner_index = (self.spinner_index + 1) % len(Icons.SPINNER)
        return frame

    def get_status_display(self):
        """Get the status display with icon and color"""
        if self.status == 'refreshing':
            return f"{Colors.CYAN}{Icons.FETCHING} Fetching data...{Colors.RESET}"
        elif self.status == 'success':
            return f"{Colors.GREEN}{Icons.SUCCESS} Last refresh successful{Colors.RESET}"
        elif self.status == 'error':
            return f"{Colors.RED}{Icons.ERROR} Refresh failed: {self.error_message}{Colors.RESET}"
        else:
            return ""


def debug_log(message):
    """Print a debug line, prefixed with the thread name when off the main thread"""
    thread_name = threading.current_thread().name
    if thread_name != 'MainThread':
        print(f"[{thread_name}] {message}")
    else:
        print(message)


class ThreadedJenkinsServer:
    """Jenkins connection proxy that gives each thread its own connection.

    python-jenkins wraps a single requests.Session, which is not guaranteed
    thread-safe; concurrent workers must not share one connection.
    """

    def __init__(self, url, username=None, password=None, verify_ssl=True):
        self._connection_args = (url, username, password)
        self._verify_ssl = verify_ssl
        self._local = threading.local()

    def _connection(self):
        conn = getattr(self._local, 'conn', None)
        if conn is None:
            conn = jenkins.Jenkins(*self._connection_args)
            conn._session.verify = self._verify_ssl
            self._local.conn = conn
        return conn

    def __getattr__(self, name):
        # Delegate everything (get_job_info, get_build_info, _session, server, ...)
        # to this thread's connection
        if name.startswith('__'):
            raise AttributeError(name)
        return getattr(self._connection(), name)


class ParallelFetcher:
    """Runs fetch tasks on a shared thread pool.

    The pool (and its worker threads) is created lazily and kept alive for the
    process lifetime, so per-thread Jenkins connections are reused across
    watch-mode refreshes. With parallel=1 (or a single task) everything runs
    inline on the calling thread, sequentially.
    """

    def __init__(self, parallel=1):
        self.parallel = max(1, parallel)
        self._executor = None

    def run(self, tasks, debug=False):
        """Run callables, returning a list of (result, exception) tuples in input order"""
        if self.parallel == 1 or len(tasks) <= 1:
            results = []
            for task in tasks:
                try:
                    results.append((task(), None))
                except Exception as e:
                    results.append((None, e))
            return results

        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self.parallel, thread_name_prefix='fetch')
        futures = [self._executor.submit(task) for task in tasks]
        results = []
        for future in futures:
            try:
                results.append((future.result(), None))
            except Exception as e:
                results.append((None, e))
        return results


def get_build_parameters(build_info):
    """Extract parameters from a build"""
    parameters = {}
    for action in build_info.get('actions', []):
        if action.get('_class') == 'hudson.model.ParametersAction':
            for param in action.get('parameters', []):
                param_name = param.get('name')
                if param_name:
                    param_value = param.get('value', param.get('defaultValue', None))
                    parameters[param_name] = param_value
    return parameters


def build_status(build_info):
    """Derive the display status from a build's API info.

    In-progress builds are RUNNING even when the pipeline has already set a
    preliminary result (UNSTABLE/FAILURE) mid-run. A finished build with no
    result (unexpected API state) is reported as UNKNOWN rather than guessed.
    """
    if build_info.get('building'):
        return 'RUNNING'
    return build_info.get('result') or 'UNKNOWN'


def get_failed_stages(server, job_name, build_num, debug=False):
    """Get the list of failed stages from a pipeline build"""
    failed_stages = []

    # Method 1: Try wfapi/describe endpoint
    try:
        base_url = server.server.rstrip('/')
        job_name_api = '/job/'.join(job_name.split('/'))
        stages_url = f"{base_url}/job/{job_name_api}/{build_num}/wfapi/describe"
        # Go through python-jenkins' request machinery so authentication and
        # SSL settings are applied (a raw session.get() would be anonymous)
        req = requests.Request('GET', stages_url)
        response = server.jenkins_request(req, add_crumb=False)

        if debug:
            debug_log(f"  wfapi URL: {stages_url}")
            debug_log(f"  wfapi status: {response.status_code}")

        if response.status_code == 200:
            stages_data = response.json()
            stages = stages_data.get('stages', [])

            if debug:
                debug_log(f"  wfapi stages found: {len(stages)}")

            for stage in stages:
                stage_name = stage.get('name')
                stage_status = stage.get('status')

                if debug:
                    debug_log(f"    - {stage_name}: {stage_status}")

                if stage_status in ['FAILED', 'FAILURE']:
                    failed_stages.append(stage_name)

            # ------------------------------------------------------------------
            # TEMPORARY WORKAROUND - remove once the Jenkins pipelines are
            # fixed to propagate failures to their stages.
            #
            # Some pipelines wrap failing steps in catchError(): the stage
            # then finishes with wfapi status SUCCESS even though an inner
            # flow node ("Error signal") is FAILED, and the error is only
            # re-raised in a later stage (where wfapi attributes it instead).
            # Jenkins' own Pipeline Overview marks such a stage as failed,
            # so we do the same: fetch the node-level wfapi describe for the
            # stages preceding the first run-level FAILED stage (that is
            # where catchError swallows errors) and treat a stage as failed
            # when any of its inner stageFlowNodes has FAILED status.
            # ------------------------------------------------------------------
            first_failed_idx = next(
                (i for i, s in enumerate(stages)
                 if s.get('status') in ('FAILED', 'FAILURE')),
                len(stages))
            for stage in stages[:first_failed_idx]:
                stage_id = stage.get('id')
                if not stage_id:
                    continue
                try:
                    node_url = (f"{base_url}/job/{job_name_api}/{build_num}"
                                f"/execution/node/{stage_id}/wfapi/describe")
                    node_response = server.jenkins_request(
                        requests.Request('GET', node_url), add_crumb=False)
                    if node_response.status_code != 200:
                        continue
                    node_data = node_response.json()
                    inner_failed = [n for n in node_data.get('stageFlowNodes', [])
                                    if n.get('status') in ('FAILED', 'FAILURE')]
                    if inner_failed and stage.get('name') not in failed_stages:
                        if debug:
                            for n in inner_failed:
                                debug_log(f"    - {stage.get('name')}: caught error "
                                          f"in inner node '{n.get('name')}'")
                        failed_stages.append(stage.get('name'))
                except Exception as e:
                    if debug:
                        debug_log(f"  Node describe failed for stage "
                                  f"'{stage.get('name')}': {type(e).__name__}: {e}")

            if failed_stages:
                # Keep the original stage order for display
                order = {s.get('name'): i for i, s in enumerate(stages)}
                failed_stages.sort(key=lambda name: order.get(name, len(order)))
                return failed_stages
    except Exception as e:
        if debug:
            debug_log(f"  wfapi method failed: {type(e).__name__}: {e}")

    # Method 2: Parse console output for stage failures
    try:
        console = server.get_build_console_output(job_name, build_num)
        lines = console.split('\n')

        for i, line in enumerate(lines):
            if '[Pipeline] stage' in line or 'Stage "' in line or "stage '" in line:
                for j in range(i, min(i+20, len(lines))):
                    if 'ERROR' in lines[j] or 'FAILED' in lines[j] or 'failed' in lines[j]:
                        if '[Pipeline] stage' in line:
                            match = re.search(r'\[Pipeline\] stage.*?\((.*?)\)', line)
                            if match:
                                stage_name = match.group(1)
                                if stage_name not in failed_stages:
                                    failed_stages.append(stage_name)
                        break

        if failed_stages:
            return failed_stages
    except Exception as e:
        if debug:
            print(f"  Console parsing method failed: {type(e).__name__}: {e}")

    return []


def get_triggered_builds(server, job_name, build_num, debug=False):
    """Find builds triggered by a parent build (child jobs) by parsing its console output

    Jenkins logs lines like:
        Starting building: devops » install_cluster #42        (pipeline 'build' steps)
        Triggering a new build of devops » install_cluster #42 (parameterized-trigger)

    Returns a list of (child_job_path, child_build_number) tuples, deduplicated, in order.
    """
    child_builds = []
    seen = set()
    try:
        console = server.get_build_console_output(job_name, build_num)
        for line in console.split('\n'):
            match = re.search(r'(?:Starting building:?|Triggering a new build of)\s+(.+?)\s*#(\d+)', line)
            if match:
                # Console uses ' » ' as folder separator (e.g. 'devops » child')
                child_job = match.group(1).strip().replace(' » ', '/')
                child_num = int(match.group(2))
                key = (child_job, child_num)
                if key not in seen:
                    seen.add(key)
                    child_builds.append(key)
                    if debug:
                        debug_log(f"    Child build found: {child_job} #{child_num}")
    except Exception as e:
        if debug:
            debug_log(f"  Child build discovery failed for #{build_num}: {type(e).__name__}: {e}")
    return child_builds


def parse_filter_params(filter_params):
    """Parse filter parameter strings like 'KEY=value' into a dict"""
    filters = {}
    if filter_params:
        for param in filter_params:
            if '=' in param:
                key, value = param.split('=', 1)
                filters[key.strip()] = value.strip()
    return filters


def matches_filter(parameters, filters):
    """Check if build parameters match the filter criteria"""
    if not filters:
        return True  # No filters means match everything

    for key, expected_value in filters.items():
        param_value = parameters.get(key)

        # Handle boolean and string representations
        if expected_value.lower() in ['true', 'false']:
            # Compare as boolean
            if expected_value.lower() == 'true':
                if param_value not in [True, 'true', 'True', 'TRUE']:
                    return False
            else:
                if param_value not in [False, 'false', 'False', 'FALSE']:
                    return False
        else:
            # Compare as string
            if str(param_value) != expected_value:
                return False

    return True


def matches_failed_stage_filter(failed_stages, stage_filters):
    """Check if a build's failed stages match the stage filter criteria

    Args:
        failed_stages: List of failed stage names for the build
        stage_filters: List of stage name filters (case-insensitive substring match, OR logic)

    Returns:
        True if no filters are given, or if any failed stage contains any filter value
    """
    if not stage_filters:
        return True  # No stage filters means match everything

    for stage in failed_stages:
        for stage_filter in stage_filters:
            if stage_filter.lower() in str(stage).lower():
                return True

    return False


def matches_status_filter(status, status_filters):
    """Check if a build's status matches the status filter criteria

    Args:
        status: Build status string (e.g. RUNNING, FAILURE)
        status_filters: List of status names (OR logic, case-insensitive)

    Returns:
        True if no filters are given, or if the status matches any filter value
    """
    if not status_filters:
        return True  # No status filters means match everything

    return str(status).upper() in (f.upper() for f in status_filters)


def format_filter_summary(filters, stage_filters, status_filters=None):
    """Build a human-readable summary of active parameter, stage and status filters"""
    parts = []
    if filters:
        parts.append(', '.join(f"{k}={v}" for k, v in filters.items()))
    if stage_filters:
        parts.append(" | ".join(f"Failed Stage: {s}" for s in stage_filters))
    if status_filters:
        parts.append(" | ".join(f"Status: {s}" for s in status_filters))
    return ' | '.join(parts) if parts else None


def fetch_job_builds(server, job_name, limit, fetcher, debug=False):
    """Fetch details for the last `limit` builds of a job.

    Prefers a single batched API call (Jenkins tree query with a {0,N} range),
    which replaces one HTTP round-trip per build. Falls back to listing build
    numbers and fetching details in parallel when the batched call is not
    supported by the server.

    Returns a list of build-info dicts, newest first.

    Raises:
        jenkins.NotFoundException: If the job does not exist / is not readable
    """
    fields = ('number', 'result', 'building', 'timestamp', 'duration', 'url',
              'actions[_class,parameters[name,value]]')
    base_url = server.server.rstrip('/')
    job_path = '/job/'.join(job_name.split('/'))
    range_suffix = f'{{0,{limit}}}' if limit else ''
    # Jenkins caps the 'builds' tree to the 100 newest builds; 'allBuilds'
    # covers older ones (at a higher server cost, like the old behavior)
    array = 'allBuilds' if (not limit or limit > 100) else 'builds'
    tree = f"{array}[{','.join(fields)}]{range_suffix}"

    builds = None
    try:
        # Go through python-jenkins' request machinery so authentication and
        # SSL settings are applied (a raw session.get() would be anonymous)
        req = requests.Request('GET', f"{base_url}/job/{job_path}/api/json",
                               params={'tree': tree})
        response = server.jenkins_request(req, add_crumb=False)
        if response.status_code == 200:
            builds = response.json().get(array, [])
            if limit:
                builds = builds[:limit]
        else:
            raise jenkins.JenkinsException(
                f"Batched build fetch returned HTTP {response.status_code}")
    except jenkins.NotFoundException:
        raise
    except Exception as e:
        if debug:
            debug_log(f"  Batched build fetch failed ({type(e).__name__}: {e}), "
                      f"falling back to per-build requests")

    if builds is None:
        # Fallback: list build numbers (cheap), then fetch details in parallel
        job_info = server.get_job_info(job_name, fetch_all_builds=not limit or limit > 100)
        numbers = [b['number'] for b in job_info.get('builds', [])]
        if limit:
            numbers = numbers[:limit]
        tasks = [lambda n=n: server.get_build_info(job_name, n) for n in numbers]
        results = fetcher.run(tasks, debug=debug)
        builds = [info for info, err in results if err is None]
        if debug:
            skipped = [err for _, err in results if err is not None]
            for err in skipped:
                debug_log(f"  Error fetching build details: {err}")

    return builds


def fetch_job_builds_causes(server, job_name, sweep_limit=50, debug=False):
    """Fetch build numbers and their causes for a job's recent builds.

    One batched tree request (same technique as `fetch_job_builds`):
        GET /job/<job_path>/api/json?tree=builds[number,actions[causes[...]]]{0,N}

    Note: a bare `actions[causes]` only serializes each cause's `_class`;
    the fields must be requested explicitly.

    Used to discover human-retriggered child builds (Rebuild plugin / replayed
    pipelines): those never log a trigger line in any parent's console, so the
    only causal link lives in the child build's own causes.

    Returns a list of {number, causes} dicts, newest first. Each `causes`
    entry may carry `_class`, `upstreamProject`, `upstreamBuild` and
    `shortDescription` (present on BuildUpstreamCause and RebuildCause).
    Best-effort: returns [] when the request fails.
    """
    base_url = server.server.rstrip('/')
    job_path = '/job/'.join(job_name.split('/'))
    tree = (f"builds[number,actions["
            f"causes[shortDescription,upstreamProject,upstreamBuild]]]"
            f"{{0,{sweep_limit}}}")
    try:
        # Go through python-jenkins' request machinery so authentication and
        # SSL settings are applied (a raw session.get() would be anonymous)
        req = requests.Request('GET', f"{base_url}/job/{job_path}/api/json",
                               params={'tree': tree})
        response = server.jenkins_request(req, add_crumb=False)
        if response.status_code != 200:
            raise jenkins.JenkinsException(
                f"Build causes fetch returned HTTP {response.status_code}")
        result = []
        for build in response.json().get('builds', []):
            causes = []
            for action in build.get('actions') or []:
                for cause in (action or {}).get('causes') or []:
                    if cause:
                        causes.append(cause)
            result.append({'number': build.get('number'), 'causes': causes})
        return result
    except Exception as e:
        if debug:
            debug_log(f"  Build causes fetch failed for {job_name} "
                      f"({type(e).__name__}: {e})")
        return []


def fetch_running_builds(server, debug=False):
    """Return the set of (job_path, number) pairs currently running server-wide.

    One call to the /computer API: every agent (and the controller) lists its
    executors' current executables. The same build can appear multiple times
    (pipeline flyweight on the controller + the real executor on an agent, plus
    stage-level sub-executables), so results are deduplicated.

    Only top-level runs are kept, recognized by a fullDisplayName like
    'RHOAI » 3.5 » ... » rhoai-upgrade #39'. Stage-level sub-executables
    ('... #39 (provision)') and placeholder entries ('part of ... #39') are
    dropped. Best-effort: returns an empty set when the request fails.
    """
    tree = ('computer[executors[currentExecutable[fullDisplayName]],'
            'oneOffExecutors[currentExecutable[fullDisplayName]]]')
    running = set()
    try:
        # Go through python-jenkins' request machinery so authentication and
        # SSL settings are applied (a raw session.get() would be anonymous)
        req = requests.Request('GET', f"{server.server.rstrip('/')}/computer/api/json",
                               params={'tree': tree})
        response = server.jenkins_request(req, add_crumb=False)
        if response.status_code != 200:
            raise jenkins.JenkinsException(
                f"Running builds fetch returned HTTP {response.status_code}")
        for computer in response.json().get('computer', []):
            for executor in (computer.get('executors') or []) + \
                            (computer.get('oneOffExecutors') or []):
                display = (executor.get('currentExecutable') or {}).get('fullDisplayName')
                if not display or '(' in display or display.startswith('part of '):
                    continue
                match = re.match(r'^(.+?) #(\d+)$', display)
                if match:
                    # Console/API folder separator ' » ' -> job path separator
                    job = match.group(1).replace(' » ', '/')
                    running.add((job, int(match.group(2))))
    except Exception as e:
        if debug:
            debug_log(f"  Running builds fetch failed ({type(e).__name__}: {e})")
        return set()
    return running


def fetch_running_build_details(server, job_name, numbers, sweep_limit=50, debug=False):
    """Fetch details (parameters, causes, timing) for specific builds of a job.

    One batched tree request over the job's newest `sweep_limit` builds (same
    technique as `fetch_job_builds`), keeping only the requested build numbers.
    Used by --all-running, where the running numbers are already known from
    the /computer API. Best-effort: returns [] when the request fails.
    """
    base_url = server.server.rstrip('/')
    job_path = '/job/'.join(job_name.split('/'))
    tree = (f"builds[number,timestamp,duration,url,"
            f"actions[parameters[name,value],"
            f"causes[shortDescription,upstreamProject,upstreamBuild]]]"
            f"{{0,{sweep_limit}}}")
    try:
        req = requests.Request('GET', f"{base_url}/job/{job_path}/api/json",
                               params={'tree': tree})
        response = server.jenkins_request(req, add_crumb=False)
        if response.status_code != 200:
            raise jenkins.JenkinsException(
                f"Running build details fetch returned HTTP {response.status_code}")
        return [b for b in response.json().get('builds', []) if b.get('number') in numbers]
    except Exception as e:
        if debug:
            debug_log(f"  Running build details fetch failed for {job_name} "
                      f"({type(e).__name__}: {e})")
        return []


def get_running_build_parent(build, job_name):
    """Best-effort parent (job_path, number) of a running build, from its causes.

    Uses the BuildUpstreamCause (a rebuilt/replayed run keeps the original
    one, so rebuilds report the true originating parent). A RebuildCause
    pointing at another build of the same job is not a parent, which the
    same-job comparison below excludes.
    """
    for action in build.get('actions') or []:
        for cause in (action or {}).get('causes') or []:
            upstream_job = str(cause.get('upstreamProject') or '')
            upstream_num = cause.get('upstreamBuild')
            if upstream_job and upstream_num is not None \
                    and upstream_job.lower() != job_name.lower():
                return upstream_job, upstream_num
    return None, None


def get_builds(server, job_name, limit=None, filter_params=None, failed_stages_filter=None,
               status_filter=None, include_children=False, fetcher=None, debug=False, quiet_mode=False):
    """Get builds for a single job, optionally filtered by parameters, failed stages and/or status

    Fetches build details in a single batched API call and runs the remaining
    HTTP requests (failed stages, child discovery, child details) in parallel
    via `fetcher`.

    Args:
        failed_stages_filter: List of failed stage names to filter by (case-insensitive
                              substring match, OR logic). Builds that did not fail at any
                              matching stage are excluded.
        status_filter: List of statuses to show (OR logic, case-insensitive, e.g.
                       ['RUNNING']). Builds with any other status are excluded.
        include_children: If True, also fetch builds triggered by each build of this job
                          (child jobs, one level deep). Filters apply to child builds too.
        fetcher: ParallelFetcher used to run HTTP requests concurrently
        quiet_mode: If True, suppress normal output (used when orchestrating multiple jobs)
        debug: If True, show extra debug information

    Raises:
        jenkins.JenkinsException: If the job cannot be accessed (bad path, no permission, ...)
    """
    if fetcher is None:
        fetcher = ParallelFetcher(parallel=1)

    filters = parse_filter_params(filter_params)
    filter_summary = format_filter_summary(filters, failed_stages_filter, status_filter)

    # --- Phase 1: batch-fetch details for the builds to check (one API call)
    build_infos = fetch_job_builds(server, job_name, limit, fetcher, debug=debug)

    # Short display name for tables (last path segment)
    job_display = job_name.rstrip('/').split('/')[-1]

    if not quiet_mode:
        print(f"Job Name: {job_display}")
        print(f"Builds Fetched: {len(build_infos)}")
        if limit is not None and limit > 0:
            print(f"Build Limit: {limit} (only checking the last {limit} builds)")
        if filter_summary:
            print(f"Filters: {filter_summary}")
        print("=" * 100)

    # Pre-compute parameters locally (no HTTP needed)
    entries = [(bi, get_build_parameters(bi)) for bi in build_infos]

    # --- Phase 2: failed stages for FAILURE builds that pass the parameter filters.
    # Running builds are skipped: wfapi would only return partial stage info,
    # and a preliminary result set mid-run must not count as final FAILURE.
    # Skipped entirely when the status filter excludes FAILURE (no stage data
    # could ever be shown).
    if status_filter and 'FAILURE' not in (s.upper() for s in status_filter):
        stage_nums = []
    else:
        stage_nums = [bi['number'] for bi, params in entries
                      if bi['result'] == 'FAILURE' and not bi.get('building')
                      and matches_filter(params, filters)]
    if stage_nums:
        tasks = [lambda n=n: get_failed_stages(server, job_name, n, debug=debug)
                 for n in stage_nums]
        results = fetcher.run(tasks, debug=debug)
        parent_stages = {n: stages if stages else []
                         for n, (stages, err) in zip(stage_nums, results)}
    else:
        parent_stages = {}

    filtered_builds = []

    # --- Phase 3: assemble the parent build rows
    for build_info, parameters in entries:
        if debug:
            debug_log(f"  Build #{build_info['number']}: status={build_info['result']}, "
                      f"params={list(parameters.keys())}")

        if not matches_filter(parameters, filters):
            continue

        status = build_status(build_info)
        if not matches_status_filter(status, status_filter):
            continue

        failed_stages = parent_stages.get(build_info['number'], []) if status == 'FAILURE' else []

        if not matches_failed_stage_filter(failed_stages, failed_stages_filter):
            continue

        filtered_builds.append({
            'job': job_name,
            'job_display': job_display,
            'parent_job': None,
            'parent_number': None,
            'parent_timestamp': build_info['timestamp'],
            'number': build_info['number'],
            'status': status,
            'building': build_info['building'],
            'timestamp': build_info['timestamp'],
            'duration': build_info['duration'],
            'url': build_info['url'],
            'parameters': parameters,
            'failed_stages': failed_stages
        })

    # --- Phase 4: child builds (jobs triggered by each build), even when the
    # parent itself was filtered out - children are independent rows
    if include_children and entries:
        # 4a: discover triggered builds (one console fetch per parent, in parallel)
        tasks = [lambda b=bi: get_triggered_builds(server, job_name, b['number'], debug=debug)
                 for bi, _ in entries]
        discovered = fetcher.run(tasks, debug=debug)

        # (child_job, child_num) -> parent build info (first parent wins)
        child_refs = {}
        for (parent_info, _), (children, err) in zip(entries, discovered):
            if err is not None:
                if debug:
                    debug_log(f"  Child discovery error for #{parent_info['number']}: {err}")
                continue
            for child_key in children or []:
                child_refs.setdefault(child_key, parent_info)

        # 4a-bis: sweep each child job's recent builds for causal links that
        # never appear in any parent console — human-retriggered builds
        # (Rebuild plugin / replayed pipelines). Two signals link a build
        # (child_job, num) to a parent:
        #   - upstream cause: some cause has upstreamProject == this watched
        #     job (case-insensitive: folder renames change the case between
        #     console and API names) and upstreamBuild among the fetched
        #     parent builds. A replay keeps the original upstream cause.
        #   - rebuild chain: a RebuildCause points at another build of the
        #     same child job already in the child set — inherit its parent.
        #     Candidates are processed in ascending build number so
        #     rebuild-of-rebuild chains resolve transitively.
        # Sequential on purpose: typically 1-5 child jobs and this code may
        # already be running inside the shared fetcher pool (no nested
        # thread-pool submissions).
        if child_refs:
            parent_by_num = {bi['number']: bi for bi, _ in entries}
            for child_job in sorted({job for job, _ in child_refs}):
                swept = fetch_job_builds_causes(server, child_job, debug=debug)
                for entry in sorted(swept, key=lambda e: e['number'] or 0):
                    num = entry['number']
                    if num is None or (child_job, num) in child_refs:
                        continue
                    parent_info = None
                    for cause in entry['causes']:
                        upstream_job = str(cause.get('upstreamProject') or '')
                        upstream_num = cause.get('upstreamBuild')
                        if not upstream_job or upstream_num is None:
                            continue
                        if upstream_job.lower() == job_name.lower() \
                                and upstream_num in parent_by_num:
                            parent_info = parent_by_num[upstream_num]
                            break
                        if upstream_job.lower() == child_job.lower() \
                                and (child_job, upstream_num) in child_refs:
                            parent_info = child_refs[(child_job, upstream_num)]
                            break
                    if parent_info is not None:
                        child_refs.setdefault((child_job, num), parent_info)
                        if debug:
                            debug_log(f"    Child build found via causes: "
                                      f"{child_job} #{num} (parent "
                                      f"{job_name} #{parent_info['number']})")

        if child_refs:
            # 4b: fetch child build details in parallel
            keys = list(child_refs.keys())
            tasks = [lambda k=k: server.get_build_info(k[0], k[1]) for k in keys]
            results = fetcher.run(tasks, debug=debug)
            child_infos = {}
            for key, (info, err) in zip(keys, results):
                if err is not None:
                    if debug:
                        debug_log(f"  Error fetching child build {key[0]} #{key[1]}: {err}")
                    continue
                child_infos[key] = info

            # 4c: failed stages for FAILURE children passing the parameter filters.
            # Running children are skipped (partial stage info, preliminary result).
            # Skipped entirely when the status filter excludes FAILURE.
            if status_filter and 'FAILURE' not in (s.upper() for s in status_filter):
                stage_keys = []
            else:
                stage_keys = [key for key, info in child_infos.items()
                              if info['result'] == 'FAILURE' and not info.get('building')
                              and matches_filter(get_build_parameters(info), filters)]
            if stage_keys:
                tasks = [lambda k=k: get_failed_stages(server, k[0], k[1], debug=debug)
                         for k in stage_keys]
                results = fetcher.run(tasks, debug=debug)
                child_stages = {k: stages if stages else []
                                for k, (stages, err) in zip(stage_keys, results)}
            else:
                child_stages = {}

            # 4d: assemble the child rows
            for (child_job, child_num), parent_info in child_refs.items():
                child_info = child_infos.get((child_job, child_num))
                if child_info is None:
                    continue

                child_params = get_build_parameters(child_info)
                if not matches_filter(child_params, filters):
                    continue

                child_status = build_status(child_info)
                if not matches_status_filter(child_status, status_filter):
                    continue

                child_failed = child_stages.get((child_job, child_num), []) \
                    if child_status == 'FAILURE' else []

                if not matches_failed_stage_filter(child_failed, failed_stages_filter):
                    continue

                filtered_builds.append({
                    'job': child_job,
                    'job_display': child_job.rstrip('/').split('/')[-1],
                    'parent_job': job_name,
                    'parent_number': parent_info['number'],
                    'parent_timestamp': parent_info['timestamp'],
                    'number': child_num,
                    'status': child_status,
                    'building': child_info['building'],
                    'timestamp': child_info['timestamp'],
                    'duration': child_info['duration'],
                    'url': child_info['url'],
                    'parameters': child_params,
                    'failed_stages': child_failed
                })

    if not quiet_mode:
        if filter_summary:
            print(f"\nCompleted! Found {len(filtered_builds)} builds matching filters: {filter_summary}")
        else:
            print(f"\nCompleted! Found {len(filtered_builds)} builds")
        print("=" * 100)

    return filtered_builds


def get_all_builds(server, jobs, limit=None, filter_params=None, failed_stages_filter=None,
                   status_filter=None, include_children=False, fetcher=None, job_fetcher=None,
                   debug=False, quiet_mode=False):
    """Fetch builds for multiple jobs and merge them into a single list

    Per-job failures (bad path, no permission, ...) are collected instead of
    aborting the whole run, so healthy jobs are still monitored.

    When include_children is True, builds triggered by each watched job's builds
    are fetched too and kept grouped right below their parent build.

    Args:
        jobs: List of job paths to fetch
        fetcher: ParallelFetcher for per-build requests within each job
        job_fetcher: ParallelFetcher for fetching the watched jobs concurrently
                    (separate from `fetcher` to avoid nested-pool deadlocks)

    Returns:
        Tuple of (builds, job_errors) where job_errors is a list of (job, error_message)
    """
    if fetcher is None:
        fetcher = ParallelFetcher(parallel=1)
    if job_fetcher is None:
        job_fetcher = ParallelFetcher(parallel=1)

    all_builds = []
    job_errors = []

    if not quiet_mode:
        print(f"\nFetching builds for {len(jobs)} job(s)...")

    tasks = [lambda j=j: get_builds(server, j, limit=limit, filter_params=filter_params,
                                    failed_stages_filter=failed_stages_filter,
                                    status_filter=status_filter,
                                    include_children=include_children, fetcher=fetcher,
                                    debug=debug, quiet_mode=True)
             for j in jobs]
    results = job_fetcher.run(tasks, debug=debug)

    for job_name, (builds, err) in zip(jobs, results):
        if err is not None:
            job_errors.append((job_name, f"{type(err).__name__}: {err}"))
            if not quiet_mode:
                print(f"\n--- Job: {job_name} --- ERROR: {err}")
        else:
            if not quiet_mode:
                print(f"\n--- Job: {job_name} ---")
                print(f"Found {len(builds)} build(s) matching filters")
            all_builds.extend(builds)

    # Sort newest-first, keeping child builds grouped directly below their
    # parent build (parents sorted by start time desc, children by start time asc)
    all_builds.sort(key=lambda b: (
        -b.get('parent_timestamp', b.get('timestamp', 0)),
        0 if b.get('parent_number') is None else 1,
        b.get('timestamp', 0)
    ))
    return all_builds, job_errors


def get_all_running_builds(server, filter_params=None, fetcher=None, debug=False, quiet_mode=False):
    """Fetch every build currently running on the server (--all-running mode).

    Running builds come from a single /computer API call; their details
    (parameters, causes) from one batched call per distinct running job. Each
    build's parent is taken from its own upstream cause when present, so no
    watched-job anchoring or console parsing is involved.

    Only parameter filters apply (-f); every row is RUNNING by construction.
    Returns a list of build rows (same schema as get_builds()), newest first.
    """
    if fetcher is None:
        fetcher = ParallelFetcher(parallel=1)

    filters = parse_filter_params(filter_params)

    running = fetch_running_builds(server, debug=debug)
    if not running:
        if not quiet_mode:
            print("\nNo builds are currently running")
            print("=" * 100)
        return []

    # Group the running build numbers per job, then fetch details in parallel
    by_job = {}
    for job, num in running:
        by_job.setdefault(job, set()).add(num)

    if not quiet_mode:
        print(f"\nFetching details for {len(running)} running build(s) "
              f"across {len(by_job)} job(s)...")

    tasks = [lambda j=j, nums=nums: fetch_running_build_details(server, j, nums, debug=debug)
             for j, nums in by_job.items()]
    results = fetcher.run(tasks, debug=debug)

    rows = []
    for (job, nums), (builds, err) in zip(by_job.items(), results):
        if err is not None:
            if debug:
                debug_log(f"  Error fetching running builds of {job}: {err}")
            continue
        found = set()
        for build in builds or []:
            num = build.get('number')
            found.add(num)
            parameters = get_build_parameters(build)
            if not matches_filter(parameters, filters):
                continue
            parent_job, parent_num = get_running_build_parent(build, job)
            rows.append({
                'job': job,
                'job_display': job.rstrip('/').split('/')[-1],
                'parent_job': parent_job,
                'parent_number': parent_num,
                'parent_timestamp': None,
                'number': num,
                'status': 'RUNNING',
                'building': True,
                'timestamp': build.get('timestamp', 0),
                'duration': build.get('duration', 0),
                'url': build.get('url'),
                'parameters': parameters,
                'failed_stages': []
            })
        missing = nums - found
        if missing and debug:
            debug_log(f"  Running builds of {job} not found in the job's newest "
                      f"builds: {sorted(missing)}")

    rows.sort(key=lambda b: -b['timestamp'])

    if not quiet_mode:
        filter_summary = format_filter_summary(filters, None, None)
        if filter_summary:
            print(f"\nCompleted! Found {len(rows)} running build(s) matching filters: "
                  f"{filter_summary}")
        else:
            print(f"\nCompleted! Found {len(rows)} running build(s)")
        print("=" * 100)

    return rows


def clear_screen():
    """Clear the terminal screen"""
    os.system('clear' if os.name == 'posix' else 'cls')


def countdown_with_spinner(seconds):
    """Display a countdown with spinner animation"""
    try:
        for remaining in range(seconds, 0, -1):
            spinner_frame = Icons.SPINNER[remaining % len(Icons.SPINNER)]
            sys.stdout.write(f'\r{Colors.CYAN}{spinner_frame} Next refresh in {remaining} seconds... (Press Ctrl+C to exit){Colors.RESET}')
            sys.stdout.flush()
            time.sleep(1)
        sys.stdout.write('\r' + ' ' * 80 + '\r')  # Clear the line
        sys.stdout.flush()
    except KeyboardInterrupt:
        raise  # Re-raise to let outer handler catch it

def show_refresh_status(refresh_status):
    """Show the refresh status"""
    print(f"{Colors.CYAN}{refresh_status.get_status_display()}{Colors.RESET}")


def display_filtered_builds(builds, last_builds=None, watch_mode=False, param_columns=None):
    """Display the filtered builds in a readable format

    `param_columns` is an ordered list of job parameter names that each get a
    dedicated table column (header = parameter name). Empty by default: only
    the fixed identity/result columns are shown.
    """
    if not builds:
        print("\nNo builds found matching the specified filters.")
        return

    param_columns = [str(col).strip() for col in (param_columns or []) if str(col).strip()]

    # Detect new builds in watch mode (keyed on job + build number, since
    # build numbers are only unique within a job)
    new_build_keys = set()
    if watch_mode and last_builds:
        current_keys = {(b.get('job'), b['number']) for b in builds}
        last_keys = {(b.get('job'), b['number']) for b in last_builds}
        new_build_keys = current_keys - last_keys

    # Header: fixed columns + one 20-char column per configured parameter
    if watch_mode:
        fixed_head = f"{'NEW':<4} {'#':<8} {'Job':<20} {'Parent':<20} {'Status':<12}"
    else:
        fixed_head = f"{'#':<8} {'Job':<20} {'Parent':<20} {'Status':<12}"
    param_head = ' '.join(f"{col:<20}" for col in param_columns)
    tail_head = f"{'Failed Stage':<30} {'Started':<20} {'Duration':<12} {'URL'}"
    header = "\n" + fixed_head + (f" {param_head}" if param_head else '') + f" {tail_head}"
    table_width = len(header) - 1  # without the leading newline

    print(header)
    print("-" * table_width)

    for build in builds:
        build_num = build['number']
        status = build['status']
        timestamp = datetime.fromtimestamp(build['timestamp'] / 1000)
        started = timestamp.strftime('%Y-%m-%d %H:%M:%S')
        duration = f"{build['duration'] / 1000:.2f}s" if build['duration'] else "N/A"
        url = build['url']

        params = build['parameters']

        job_display = str(build.get('job_display') or '-')
        failed_stages = build.get('failed_stages', [])
        failed_stage_str = ', '.join(failed_stages) if failed_stages else '-'

        # Parent reference for child builds (e.g. 'test_matrix_run #527')
        parent_number = build.get('parent_number')
        if parent_number:
            parent_str = f"{str(build.get('parent_job', '')).rstrip('/').split('/')[-1]} #{parent_number}"
        else:
            parent_str = '-'

        # Truncate long values
        if len(job_display) > 18:
            job_display = job_display[:15] + "..."
        if len(parent_str) > 18:
            parent_str = parent_str[:15] + "..."
        if len(failed_stage_str) > 28:
            failed_stage_str = failed_stage_str[:25] + "..."

        # Extra columns: one per configured parameter, 18-char truncation
        param_values = []
        for col in param_columns:
            value = str(params.get(col, 'N/A'))
            if len(value) > 18:
                value = value[:15] + "..."
            param_values.append(f"{value:<20}")

        # Format the line
        if watch_mode:
            new_indicator = f"{Colors.CYAN}NEW{Colors.RESET}" if (build.get('job'), build_num) in new_build_keys else "   "
            prefix = f"{new_indicator:<4} {build_num:<8} {job_display:<20} {parent_str:<20} {status:<12}"
        else:
            prefix = f"{build_num:<8} {job_display:<20} {parent_str:<20} {status:<12}"
        tail = f"{failed_stage_str:<30} {started:<20} {duration:<12} {url}"
        line = ' '.join([prefix] + param_values + [tail])

        # Color-code by status
        if status == 'FAILURE':
            print(f"{Colors.RED}{Colors.BOLD}{line}{Colors.RESET}")
        elif status == 'UNSTABLE':
            print(f"{Colors.YELLOW}{line}{Colors.RESET}")
        elif status == 'SUCCESS':
            print(f"{Colors.GREEN}{line}{Colors.RESET}")
        elif status == 'ABORTED':
            print(f"{Colors.MAGENTA}{line}{Colors.RESET}")
        elif status == 'RUNNING':
            print(f"{Colors.BLUE}{line}{Colors.RESET}")
        else:
            print(line)

    # Summary
    sep_len = table_width
    print("\n" + "=" * sep_len)

    status_counts = {}
    for build in builds:
        status = build['status']
        status_counts[status] = status_counts.get(status, 0) + 1

    if watch_mode:
        # Compact summary for watch mode
        summary_parts = []
        for status, count in sorted(status_counts.items()):
            if status == 'FAILURE':
                summary_parts.append(f"{Colors.RED}{Colors.BOLD}{status}: {count}{Colors.RESET}")
            elif status == 'SUCCESS':
                summary_parts.append(f"{Colors.GREEN}{status}: {count}{Colors.RESET}")
            elif status == 'UNSTABLE':
                summary_parts.append(f"{Colors.YELLOW}{status}: {count}{Colors.RESET}")
            elif status == 'RUNNING':
                summary_parts.append(f"{Colors.BLUE}{status}: {count}{Colors.RESET}")
            else:
                summary_parts.append(f"{status}: {count}")

        print("Summary: " + " | ".join(summary_parts) + f" | Total: {len(builds)}")

        if new_build_keys:
            print(f"{Colors.CYAN}New builds since last check: {len(new_build_keys)}{Colors.RESET}")
    else:
        # Detailed summary for one-time mode
        print("Summary:")
        for status, count in sorted(status_counts.items()):
            if status == 'FAILURE':
                print(f"  {Colors.RED}{Colors.BOLD}{status}: {count}{Colors.RESET}")
            elif status == 'SUCCESS':
                print(f"  {Colors.GREEN}{status}: {count}{Colors.RESET}")
            elif status == 'UNSTABLE':
                print(f"  {Colors.YELLOW}{status}: {count}{Colors.RESET}")
            else:
                print(f"  {status}: {count}")

        print(f"  Total: {len(builds)}")

        # Show failed builds details
        failed_builds = [b for b in builds if b['status'] == 'FAILURE']
        if failed_builds:
            print("\n" + "=" * table_width)
            print(f"{Colors.RED}{Colors.BOLD}FAILED BUILDS DETAILS:{Colors.RESET}")
            print("-" * table_width)
            for build in failed_builds:
                params = build['parameters']
                failed_stages = build.get('failed_stages', [])

                print(f"\n{Colors.RED}{Colors.BOLD}Build #{build['number']}{Colors.RESET}")
                print(f"  Job: {build.get('job', 'N/A')}")
                if build.get('parent_number'):
                    print(f"  Parent Build: {build.get('parent_job')} #{build['parent_number']}")
                print(f"  URL: {build['url']}")
                if failed_stages:
                    print(f"  {Colors.RED}Failed Stage(s): {', '.join(failed_stages)}{Colors.RESET}")
                else:
                    print(f"  Failed Stage(s): Unable to determine")
                for col in param_columns:
                    print(f"  {col}: {params.get(col, 'N/A')}")
                print(f"  Started: {datetime.fromtimestamp(build['timestamp'] / 1000).strftime('%Y-%m-%d %H:%M:%S')}")
                print(f"  Duration: {build['duration'] / 1000:.2f}s" if build['duration'] else "  Duration: N/A")


def save_to_json(builds, filename="jenkins_builds_status.json", debug=False):
    """Save the filtered builds to a JSON file"""
    try:
        with open(filename, 'w') as f:
            json.dump(builds, f, indent=2)
        print(f"\nResults saved to: {filename}")
        if debug:
            print(f"  Saved {len(builds)} builds to JSON")
    except Exception as e:
        print(f"Error saving to JSON: {e}")
        if debug:
            import traceback
            traceback.print_exc()


def save_to_csv(builds, filename="jenkins_builds_status.csv", param_columns=None, debug=False):
    """Save the filtered builds to a CSV file

    Each configured parameter column becomes a dedicated CSV field named
    after the parameter; all other build parameters follow as extra fields.
    """
    param_columns = [str(col).strip() for col in (param_columns or []) if str(col).strip()]
    try:
        with open(filename, 'w', newline='') as f:
            if not builds:
                return

            param_keys = set()
            for build in builds:
                param_keys.update(build['parameters'].keys())

            fieldnames = ['job', 'parent_job', 'parent_number', 'number', 'status', 'building', 'timestamp', 'started_datetime',
                         'duration_seconds', 'url'] + param_columns + ['failed_stages']

            # Extra fields for parameters that are not already dedicated columns
            other_params = sorted(param_keys - set(param_columns) - {'MY_JOB_PARAMETER'})
            fieldnames.extend(other_params)

            if debug:
                print(f"  CSV columns: {fieldnames}")

            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()

            for build in builds:
                params = build['parameters']
                failed_stages = build.get('failed_stages', [])

                row = {
                    'job': build.get('job', ''),
                    'parent_job': build.get('parent_job') or '',
                    'parent_number': build.get('parent_number') or '',
                    'number': build['number'],
                    'status': build['status'],
                    'building': build['building'],
                    'timestamp': build['timestamp'],
                    'started_datetime': datetime.fromtimestamp(build['timestamp'] / 1000).strftime('%Y-%m-%d %H:%M:%S'),
                    'duration_seconds': build['duration'] / 1000 if build['duration'] else 0,
                    'url': build['url'],
                    'failed_stages': ', '.join(failed_stages) if failed_stages else '',
                }
                for col in param_columns:
                    row[col] = params.get(col, '')
                for key in other_params:
                    row[key] = params.get(key, '')

                writer.writerow(row)

        print(f"Results saved to CSV: {filename}")
        if debug:
            print(f"  Saved {len(builds)} builds to CSV with {len(fieldnames)} columns")
    except Exception as e:
        print(f"Error saving to CSV: {e}")
        if debug:
            import traceback
            traceback.print_exc()

def show_intro(user_info, version, jobs, limit=None, filter_params=None, failed_stages_filter=None,
               status_filter=None, include_children=False, parallel=None, all_running=False,
               preset_name=None, preset_path=None):
    """Show the watch mode introduction header"""
    print(f"{Colors.BOLD}JENKINS BUILD MONITOR - WATCH MODE{Colors.RESET}")
    print(f"Jenkins: {version}")
    print(f"User: {user_info['fullName']}")

    if preset_name:
        print(f"Preset: {preset_name} ({preset_path})")

    if all_running:
        print("Scope: All currently running builds on the server")
    elif len(jobs) == 1:
        print(f"Job: {jobs[0]}")
    else:
        print(f"Jobs ({len(jobs)}):")
        for job in jobs:
            print(f"  - {job}")

    # Build limit info
    if all_running:
        print(f"Showing: Currently running builds only")
    elif limit:
        print(f"Showing: Last {limit} builds per job")
    else:
        print(f"Showing: All builds")

    if include_children:
        print(f"Child Jobs: Included (builds triggered by the watched jobs)")

    if parallel is not None:
        print(f"Parallel: {parallel} concurrent request(s)")

    # Filter info
    filters = parse_filter_params(filter_params)
    filter_summary = format_filter_summary(filters, failed_stages_filter, status_filter)
    if filter_summary:
        print(f"Filters: {filter_summary}")
    else:
        print(f"Filters: None (showing all builds)")

def show_iteration_header(iteration, refresh_status):
    current_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"{Colors.BOLD}JENKINS BUILD MONITOR{Colors.RESET} | Last updated: {current_time} | Iteration: {iteration} | {refresh_status.get_status_display()}")
    print("=" * 160)


# ---------------------------------------------------------------------------
# Presets: store the whole job configuration in a TOML file and select it
# by name (--preset <name>, name = filename without the .toml extension).
# A preset is the exclusive source of configuration: when --preset is used,
# only credentials/runtime flags may appear on the command line.
# ---------------------------------------------------------------------------

class PresetError(Exception):
    """Raised when a preset file cannot be found, parsed or validated."""


# Keys allowed in preset files, grouped by expected type (used for
# validation and for the error message listing valid keys)
PRESET_LIST_KEYS = ('jobs', 'filters', 'failed_stages', 'status', 'param_columns')
PRESET_STR_KEYS = ('json_file', 'csv_file')
PRESET_INT_KEYS = ('limit', 'parallel', 'interval')  # limit >= 0, others >= 1
PRESET_BOOL_KEYS = ('include_children', 'verify_ssl')
PRESET_ALLOWED_KEYS = PRESET_LIST_KEYS + PRESET_STR_KEYS + PRESET_INT_KEYS + PRESET_BOOL_KEYS

# Keys rejected on purpose, with the reason shown in the error message
PRESET_REJECTED_KEYS = {
    'user': 'credentials must stay in env vars / CLI, not in files that might be committed',
    'token': 'credentials must stay in env vars / CLI, not in files that might be committed',
    'url': 'connection settings must stay in env vars / CLI',
    'watch': 'runtime mode choice: the same preset works for both one-shot and watch (-w)',
}

# Configuration options that cannot be typed on the command line when a
# preset is active (param name in main() -> CLI flag spelling for errors)
PRESET_EXCLUSIVE_PARAMS = (
    ('jobs', '--job'),
    ('limit', '-l/--limit'),
    ('filter_params', '-f/--filter'),
    ('failed_stage_filter', '-s/--failed-stage'),
    ('status_filter', '--status'),
    ('include_children', '-c/--include-children'),
    ('all_running', '--all-running'),
    ('parallel', '-p/--parallel'),
    ('interval', '-i/--interval'),
    ('param_columns', '--param-column'),
)


def preset_search_dirs():
    """Directories searched for preset files, in priority order (first hit wins)."""
    dirs = []
    env_dir = os.environ.get('JENKINS_MONITOR_PRESETS_DIR')
    if env_dir:
        dirs.append(Path(env_dir))
    dirs.append(Path.cwd() / 'presets')
    dirs.append(Path.home() / '.config' / 'jenkins_monitor' / 'presets')
    return dirs


def find_preset_file(name):
    """Return the path of the preset file for `name`, or None if not found."""
    # The name selects a file, so refuse anything that could escape the
    # search directories (path traversal)
    if not name or any(sep in name for sep in ('/', '\\')) or name in ('.', '..'):
        raise PresetError(f"invalid preset name '{name}'")
    for directory in preset_search_dirs():
        candidate = directory / f"{name}.toml"
        if candidate.is_file():
            return candidate
    return None


def load_preset(path):
    """Load and validate a preset file. Returns the parsed dict.

    Raises PresetError with a user-facing message on any problem:
    malformed TOML, unknown keys (typo protection), rejected keys
    (credentials/watch), wrong value types, or a missing job list.
    """
    try:
        with open(path, 'rb') as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise PresetError(f"malformed TOML in {path}: {e}")
    except UnicodeDecodeError as e:
        # tomllib decodes as UTF-8 before parsing; a non-UTF-8 file fails here
        raise PresetError(f"preset file {path} is not valid UTF-8: {e}")
    except OSError as e:
        raise PresetError(f"cannot read preset file {path}: {e}")

    for key in data:
        if key in PRESET_REJECTED_KEYS:
            raise PresetError(f"preset key '{key}' is not allowed: {PRESET_REJECTED_KEYS[key]}")
        if key not in PRESET_ALLOWED_KEYS:
            raise PresetError(f"unknown preset key '{key}'. Valid keys: "
                              f"{', '.join(sorted(PRESET_ALLOWED_KEYS))}")

    for key in PRESET_LIST_KEYS:
        if key in data and (not isinstance(data[key], list)
                            or not all(isinstance(item, str) and item.strip() for item in data[key])):
            raise PresetError(f"preset key '{key}' must be a list of non-empty strings")

    # Parameter filters must be parseable KEY=value entries: a typo like
    # "ENV:prod" would be silently dropped by parse_filter_params() and the
    # filter would end up matching every build
    for entry in data.get('filters', []):
        key, sep, _value = entry.partition('=')
        if not sep or not key.strip():
            raise PresetError(f"preset key 'filters': invalid entry '{entry}' in {path} "
                              f"(expected KEY=value)")

    for key in PRESET_STR_KEYS:
        if key in data and not (isinstance(data[key], str) and data[key].strip()):
            raise PresetError(f"preset key '{key}' must be a non-empty string")

    for key in PRESET_INT_KEYS:
        if key in data:
            value = data[key]
            # bool is a subclass of int in Python: reject True/False explicitly
            if isinstance(value, bool) or not isinstance(value, int):
                raise PresetError(f"preset key '{key}' must be an integer")
            minimum = 0 if key == 'limit' else 1
            if value < minimum:
                raise PresetError(f"preset key '{key}' must be >= {minimum}")

    for key in PRESET_BOOL_KEYS:
        if key in data and not isinstance(data[key], bool):
            raise PresetError(f"preset key '{key}' must be true or false")

    # With --job not combinable with --preset, the preset is the only
    # possible source of the job list
    if not data.get('jobs'):
        raise PresetError("preset must define a non-empty 'jobs' list "
                          "(e.g. jobs = [\"team/pipelineA\"])")

    return data


def collect_presets():
    """Find all preset files across the search dirs (first hit wins per name).

    Returns a list of (name, path) tuples sorted by name.
    """
    presets = []
    seen = set()
    for directory in preset_search_dirs():
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob('*.toml')):
            name = path.stem
            if name in seen:
                continue
            seen.add(name)
            presets.append((name, path))
    return sorted(presets)


def print_preset_list():
    """List available presets with their source path and the keys they set."""
    presets = collect_presets()
    if not presets:
        click.echo("No presets found.")
        click.echo("Search directories (first hit wins):")
        for directory in preset_search_dirs():
            click.echo(f"  {directory}")
        click.echo("Create a preset as a TOML file inside one of these directories "
                    "(see presets/example.toml in the repository).")
        return
    click.echo("Available presets:")
    for name, path in presets:
        click.echo(f"  {name}  ({path})")
        try:
            data = load_preset(path)
            click.echo(f"    keys: {', '.join(sorted(data))}")
        except PresetError as e:
            click.echo(f"    {Colors.YELLOW}warning: {e}{Colors.RESET}")


def _list_presets_callback(ctx, param, value):
    """Eager callback for --list-presets: print the preset list and exit.

    Runs during argument parsing (like --help), before the required
    --user/--token options are validated, so it works without credentials.
    """
    if not value or ctx.resilient_parsing:
        return value
    print_preset_list()
    ctx.exit(0)


@click.command()
@click.option('--url', default='https://jenkins.example.com',
              envvar='JENKINS_URL', help='Jenkins server URL')
@click.option('--job', 'jobs', multiple=True, required=False,
              envvar='JENKINS_JOB',
              help='Jenkins job path to monitor. Can be used multiple times to watch several jobs at once '
                   '(e.g., --job team/pipelineA --job team/pipelineB). The JENKINS_JOB env var also '
                   'supports comma-separated job paths. Not needed with --all-running.')
@click.option('--user', envvar='JENKINS_USER', required=True,
              help='Jenkins username (or set JENKINS_USER env var)')
@click.option('--token', envvar='JENKINS_TOKEN', required=True,
              help='Jenkins API token (or set JENKINS_TOKEN env var)')
@click.option('--limit', '-l', default=10, type=int,
              help='Number of builds to check (0 = all builds)')
@click.option('--filter', '-f', 'filter_params', multiple=True,
              help='Filter builds by parameter (e.g., -f MY_JOB_PARAMETER=true -f ENV=prod). Can be used multiple times. If not specified, shows all builds.')
@click.option('--failed-stage', '-s', 'failed_stage_filter', multiple=True,
              help='Show only builds that failed at this stage (case-insensitive substring match, e.g. -s "Install Cluster"). Can be used multiple times (OR logic). Non-failed builds are excluded.')
@click.option('--status', 'status_filter', multiple=True,
              help='Show only builds with this status (e.g. --status RUNNING). One of: SUCCESS, '
                   'FAILURE, UNSTABLE, ABORTED, RUNNING, UNKNOWN. Can be used multiple times or '
                   'comma-separated (OR logic).')
@click.option('--param-column', 'param_columns', multiple=True,
              help='Show an extra table column (and CSV field) for this job parameter, named '
                   'after the parameter (e.g. --param-column ENV_TYPE). Can be used multiple '
                   'times; no extra columns by default.')
@click.option('--include-children', '-c', is_flag=True,
              help='Also fetch builds triggered by each build of the watched jobs (child jobs, one '
                   'level deep), e.g. install-cluster jobs triggered by a matrix run. Child builds '
                   'are shown grouped under their parent and filters apply to them too.')
@click.option('--all-running', 'all_running', is_flag=True,
              help='Report every build currently running on the server, one row per build, with its '
                   'parent taken from the build\'s upstream cause when present. Standalone mode: '
                   'cannot be combined with --job, -c, -s, --status or -l; only -f parameter '
                   'filters apply.')
@click.option('--parallel', '-p', default=4, type=int, show_default=True,
              help='Number of concurrent Jenkins API requests (1 = sequential). Lower this if the '
                   'server throttles or errors out under load.')
@click.option('--watch', '-w', is_flag=True,
              help='Enable watch mode (continuous monitoring)')
@click.option('--interval', '-i', default=30, type=int,
              help='Watch mode refresh interval in seconds')
@click.option('--no-verify-ssl', is_flag=True,
              help='Disable SSL certificate verification')
@click.option('--save/--no-save', default=True,
              help='Save results to JSON/CSV files (one-time mode only)')
@click.option('--json-file', default='jenkins_builds_status.json',
              help='JSON output filename')
@click.option('--csv-file', default='jenkins_builds_status.csv',
              help='CSV output filename')
@click.option('--debug', '-d', is_flag=True,
              help='Enable debug mode with verbose output (one-time mode only)')
@click.option('--preset', 'preset_name',
              help='Load the whole job configuration from a preset file (TOML). '
                   'The preset is the exclusive source of configuration: only --user, --token, '
                   '--url, --json-file, --csv-file, --no-verify-ssl, --debug, -w/--watch and '
                   '--save/--no-save may be combined with it. See --list-presets.')
@click.option('--list-presets', is_flag=True, is_eager=True, expose_value=False,
              callback=_list_presets_callback,
              help='List available presets and exit')
def main(url, jobs, user, token, limit, filter_params, failed_stage_filter, status_filter, include_children, all_running, parallel, watch, interval, no_verify_ssl, save, json_file, csv_file, debug, preset_name, param_columns):
    """
    Jenkins Build Monitor - Monitor one or more Jenkins jobs, optionally filtered by parameters

    \b
    Examples:

    #### Set credentials ####
      export JENKINS_USER=myuser
      export JENKINS_TOKEN=mytoken

    #### One-time report (last 10 builds of a job) ####
      python jenkins_monitor.py --job team/pipelineA

    #### Watch multiple jobs (refresh every 30 seconds) ####
      python jenkins_monitor.py --job team/pipelineA --job team/pipelineB --watch

    #### Include child jobs triggered by the watched jobs ####
      python jenkins_monitor.py --job devops/test_matrix_run --include-children --watch

    #### Watch mode with filters ####
      python jenkins_monitor.py --job team/pipelineA --watch -f MY_JOB_PARAMETER=true

    #### Only builds failing at a specific stage ####
      python jenkins_monitor.py --job team/pipelineA -s "Install Cluster"

    #### Only builds with a specific status ####
      python jenkins_monitor.py --job team/pipelineA --status RUNNING --watch

    #### Everything currently running on the server ####
      python jenkins_monitor.py --all-running -f ENV_TYPE=selfmanaged --watch

    #### Use a preset (whole configuration stored in a TOML file) ####
      python jenkins_monitor.py --preset install-cluster-failures --watch
    """
    try:
        # --- Preset mode: load the whole configuration from a TOML file ---
        preset_path = None
        if preset_name is not None:
            ctx = click.get_current_context()

            # A preset is the exclusive source of job configuration: any
            # configuration flag typed on the command line is an error.
            # Ambient values from env vars (e.g. JENKINS_JOB) do not count
            # as "typed" and are simply overridden by the preset.
            rejected_flags = sorted(
                flag for param, flag in PRESET_EXCLUSIVE_PARAMS
                if ctx.get_parameter_source(param) is click.ParameterSource.COMMANDLINE
            )
            if rejected_flags:
                click.echo(f"{Colors.RED}Error: --preset cannot be combined with: "
                           f"{', '.join(rejected_flags)}. When using a preset, only --user, "
                           f"--token, --url, --json-file, --csv-file, --no-verify-ssl, "
                           f"--debug, -w/--watch and --save/--no-save are allowed; everything "
                           f"else comes from the preset file.{Colors.RESET}", err=True)
                sys.exit(1)

            if jobs and ctx.get_parameter_source('jobs') is click.ParameterSource.ENVIRONMENT:
                print(f"{Colors.YELLOW}NOTE: JENKINS_JOB environment variable ignored, "
                      f"the preset provides the job list{Colors.RESET}")

            preset_path = find_preset_file(preset_name)
            if preset_path is None:
                available = ', '.join(name for name, _ in collect_presets()) or 'none found'
                search_dirs = '\n  '.join(str(d) for d in preset_search_dirs())
                click.echo(f"{Colors.RED}Error: preset '{preset_name}' not found. "
                           f"Available presets: {available}\nSearched in:\n  {search_dirs}"
                           f"{Colors.RESET}", err=True)
                sys.exit(1)
            preset = load_preset(preset_path)  # PresetError is caught below

            # Apply the preset. For the flags that are also preset keys,
            # an explicitly given CLI flag wins over the preset value.
            jobs = tuple(preset['jobs'])
            limit = preset.get('limit', limit)
            include_children = preset.get('include_children', include_children)
            parallel = preset.get('parallel', parallel)
            interval = preset.get('interval', interval)
            filter_params = tuple(preset.get('filters', ()))
            failed_stage_filter = tuple(preset.get('failed_stages', ()))
            status_filter = tuple(preset.get('status', ()))
            param_columns = tuple(preset.get('param_columns', ()))
            if ctx.get_parameter_source('no_verify_ssl') is click.ParameterSource.COMMANDLINE:
                no_verify_ssl = True  # CLI forces verification off, regardless of the preset
            else:
                no_verify_ssl = not preset.get('verify_ssl', True)
            if ctx.get_parameter_source('json_file') is not click.ParameterSource.COMMANDLINE:
                json_file = preset.get('json_file', json_file)
            if ctx.get_parameter_source('csv_file') is not click.ParameterSource.COMMANDLINE:
                csv_file = preset.get('csv_file', csv_file)

        # Convert limit
        build_limit = limit if limit > 0 else None

        # Normalize the job list: split comma-separated entries (e.g. from
        # JENKINS_JOB="jobA,jobB") while keeping multiple --job flags
        job_list = []
        for j in jobs:
            job_list.extend(part.strip() for part in j.split(',') if part.strip())

        # --all-running is a standalone mode: server-wide running builds,
        # no watched jobs. An explicit --job on the command line is an error,
        # but JENKINS_JOB from the environment is ambient configuration and
        # is simply ignored in this mode.
        if all_running:
            ctx = click.get_current_context()
            if job_list and ctx.get_parameter_source('jobs') is click.ParameterSource.COMMANDLINE:
                click.echo(f"{Colors.RED}Error: --job cannot be combined with --all-running "
                           f"(it reports every running build on the server, no watched jobs){Colors.RESET}",
                           err=True)
                sys.exit(1)
            if job_list:
                print(f"{Colors.YELLOW}NOTE: JENKINS_JOB environment variable ignored "
                      f"in --all-running mode{Colors.RESET}")
                job_list = []
        if not all_running and not job_list:
            click.echo(f"{Colors.RED}Error: at least one --job is required "
                       f"(or use --all-running to report all running builds){Colors.RESET}", err=True)
            sys.exit(1)

        # Normalize the status filter: split comma-separated entries,
        # uppercase, and validate against the known status names
        valid_statuses = {'SUCCESS', 'FAILURE', 'UNSTABLE', 'ABORTED', 'RUNNING', 'UNKNOWN'}
        status_list = []
        for entry in status_filter:
            for part in entry.split(','):
                part = part.strip().upper()
                if part:
                    status_list.append(part)
        invalid = sorted(set(status_list) - valid_statuses)
        if invalid:
            source = "preset 'status'" if preset_name else '--status'
            click.echo(f"{Colors.RED}Error: invalid {source} value(s): {', '.join(invalid)}. "
                       f"Valid values: {', '.join(sorted(valid_statuses))}{Colors.RESET}", err=True)
            sys.exit(1)

        # In --all-running mode every row is RUNNING by construction and there
        # is no history or child concept, so these options cannot do anything
        if all_running:
            incompatible = []
            if include_children:
                incompatible.append('-c/--include-children')
            if failed_stage_filter:
                incompatible.append('-s/--failed-stage')
            if status_list:
                incompatible.append('--status')
            ctx = click.get_current_context()
            if ctx.get_parameter_source('limit') is click.ParameterSource.COMMANDLINE:
                incompatible.append('-l/--limit')
            if incompatible:
                click.echo(f"{Colors.RED}Error: --all-running cannot be combined with: "
                           f"{', '.join(incompatible)}. In this mode every row is a "
                           f"currently running build; only -f parameter filters apply, "
                           f"and there is no history or child-jobs concept.{Colors.RESET}",
                           err=True)
                sys.exit(1)

        # Warn before the first Jenkins request is made (not after login),
        # so the user knows verification is off before any TLS connection
        if no_verify_ssl:
            print(f"{Colors.YELLOW}WARNING: SSL verification disabled{Colors.RESET}")

        # Connect to Jenkins (thread-safe proxy: each worker thread gets its
        # own connection, since python-jenkins' session is not thread-safe)
        server = ThreadedJenkinsServer(url, username=user, password=token,
                                       verify_ssl=not no_verify_ssl)

        # Verify connection
        jenkins_user = server.get_whoami()
        version = server.get_version()

        # Shared thread pools, created once and reused across watch refreshes:
        # - fetcher: per-build requests within each job (stages, consoles, children)
        # - job_fetcher: fetches the watched jobs concurrently
        # (kept separate to avoid nested-pool deadlocks)
        fetcher = ParallelFetcher(parallel)
        job_fetcher = ParallelFetcher(parallel)

        if watch:
            # Watch mode
            show_intro(jenkins_user, version, job_list, build_limit, filter_params, failed_stage_filter,
                       status_list, include_children, parallel=parallel, all_running=all_running,
                       preset_name=preset_name, preset_path=preset_path)

            print(f"Refresh interval: {interval} seconds")
            print(f"\n{Colors.CYAN}Press Ctrl+C to exit{Colors.RESET}\n")

            last_builds = None
            iteration = 0
            refresh_status = RefreshStatus()

            while True:
                try:
                    iteration += 1
                    refresh_status.start_refresh()
                    show_refresh_status(refresh_status)
                    # Get builds from all jobs
                    try:
                        if all_running:
                            builds = get_all_running_builds(server, filter_params=filter_params,
                                                            fetcher=fetcher, debug=False,
                                                            quiet_mode=True)
                            job_errors = []
                        else:
                            builds, job_errors = get_all_builds(server, job_list, limit=build_limit,
                                                                filter_params=filter_params,
                                                                failed_stages_filter=failed_stage_filter,
                                                                status_filter=status_list,
                                                                include_children=include_children,
                                                                fetcher=fetcher, job_fetcher=job_fetcher,
                                                                debug=False, quiet_mode=True)
                        if job_errors and not builds:
                            refresh_status.complete_error(
                                f"{len(job_errors)} of {len(job_list)} job(s) failed: "
                                + "; ".join(f"{j}: {e}" for j, e in job_errors))
                        else:
                            refresh_status.complete_success()
                    except Exception as e:
                        refresh_status.complete_error(str(e))
                        builds = last_builds if last_builds else []
                        job_errors = []

                    show_refresh_status(refresh_status)

                    # Clear screen and show header
                    if iteration > 1:
                        clear_screen()
                        show_intro(jenkins_user, version, job_list, build_limit, filter_params,
                                   failed_stage_filter, status_list, include_children, parallel=parallel,
                                   all_running=all_running, preset_name=preset_name,
                                   preset_path=preset_path)
                        # The clear screen erased the refresh status lines that
                        # the iteration header overwrites below - print two
                        # disposable lines so the intro itself is preserved
                        show_refresh_status(refresh_status)
                        print()

                    # Update header with final status
                    # Move cursor up 2 lines to overwrite the disposable
                    # refresh-status lines (header + separator)
                    sys.stdout.write('\033[F' * 2)
                    sys.stdout.flush()
                    show_iteration_header(iteration, refresh_status)

                    # Warn about jobs that could not be fetched (others still monitored)
                    for job_name, err in job_errors:
                        print(f"{Colors.YELLOW}{Icons.WARNING} Job {job_name}: {err} - skipped{Colors.RESET}")

                    # Note watched jobs whose builds (and children) all got
                    # filtered out, so silent absences are easier to explain
                    empty_jobs = [j for j in job_list
                                  if not any(b.get('job') == j or b.get('parent_job') == j
                                             for b in builds)]
                    for job_name in empty_jobs:
                        print(f"{Colors.CYAN}{Icons.WARNING} Job {job_name}: no builds matched the current filters{Colors.RESET}")

                    # Display results
                    display_filtered_builds(builds, last_builds=last_builds, watch_mode=True,
                                            param_columns=param_columns)

                    last_builds = builds

                    # Show countdown with spinner
                    print()  # Blank line before countdown
                    countdown_with_spinner(interval)

                except KeyboardInterrupt:
                    print(f"\n\n{Colors.YELLOW}Exiting watch mode...{Colors.RESET}")
                    break

        else:
            # One-time mode
            print(f"Connected to Jenkins {version}")
            print(f"Authenticated as: {jenkins_user['fullName']}")

            if all_running:
                print(f"Mode: All currently running builds on the server")
            elif len(job_list) == 1:
                print(f"Job: {job_list[0]}")
            else:
                print(f"Jobs ({len(job_list)}):")
                for job_name in job_list:
                    print(f"  - {job_name}")

            if include_children and not all_running:
                print(f"Child Jobs: Included (builds triggered by the watched jobs)")

            print(f"Parallel: {parallel} concurrent request(s)")

            if preset_name:
                print(f"Preset: {preset_name} ({preset_path})")

            if all_running:
                print(f"Configuration: Reporting all currently running builds")
            elif build_limit:
                print(f"Configuration: Checking last {build_limit} builds per job (use --limit=0 for all builds)")
            else:
                print(f"Configuration: Checking ALL builds")

            filter_summary = format_filter_summary(parse_filter_params(filter_params), failed_stage_filter, status_list)
            if filter_summary:
                print(f"Filters: {filter_summary}")
            else:
                print(f"Filters: None (showing all builds)")

            if debug:
                print(f"{Colors.CYAN}DEBUG MODE ENABLED{Colors.RESET}")

            print("=" * 100)

            # Get builds from all jobs
            if all_running:
                builds = get_all_running_builds(server, filter_params=filter_params,
                                                fetcher=fetcher, debug=debug, quiet_mode=False)
                job_errors = []
            else:
                builds, job_errors = get_all_builds(server, job_list, limit=build_limit,
                                                    filter_params=filter_params,
                                                    failed_stages_filter=failed_stage_filter,
                                                    status_filter=status_list,
                                                    include_children=include_children,
                                                    fetcher=fetcher, job_fetcher=job_fetcher,
                                                    debug=debug, quiet_mode=False)

            # Warn about jobs that could not be fetched
            for job_name, err in job_errors:
                print(f"{Colors.YELLOW}{Icons.WARNING} Job {job_name}: {err} - skipped{Colors.RESET}")

            # Display results
            display_filtered_builds(builds, watch_mode=False, param_columns=param_columns)

            # Save to files
            if save and builds:
                save_to_json(builds, json_file, debug=debug)
                save_to_csv(builds, csv_file, param_columns=param_columns, debug=debug)

    except PresetError as e:
        click.echo(f"{Colors.RED}Error loading preset: {e}{Colors.RESET}", err=True)
        sys.exit(1)
    except jenkins.JenkinsException as e:
        click.echo(f"{Colors.RED}Failed to connect to Jenkins: {e}{Colors.RESET}", err=True)
        click.echo("\nTips:")
        click.echo("1. Make sure your username and API token are correct")
        click.echo("2. Generate API token from: Jenkins -> User -> Configure -> API Token")
        click.echo("3. Check if you have permission to access this job")
        sys.exit(1)
    except KeyboardInterrupt:
        print(f"\n\n{Colors.YELLOW}Exiting...{Colors.RESET}")
    except Exception as e:
        click.echo(f"{Colors.RED}Error: {e}{Colors.RESET}", err=True)
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
