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
import json
import os
import urllib3
import re
import time
import sys
import csv
import click
from datetime import datetime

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


def get_failed_stages(server, job_name, build_num, debug=False):
    """Get the list of failed stages from a pipeline build"""
    failed_stages = []

    # Method 1: Try wfapi/describe endpoint
    try:
        base_url = server.server.rstrip('/')
        job_name_api = '/job/'.join(job_name.split('/'))
        stages_url = f"{base_url}/job/{job_name_api}/{build_num}/wfapi/describe"
        response = server._session.get(stages_url)

        if debug:
            print(f"  wfapi URL: {stages_url}")
            print(f"  wfapi status: {response.status_code}")

        if response.status_code == 200:
            stages_data = response.json()

            if debug:
                print(f"  wfapi stages found: {len(stages_data.get('stages', []))}")

            for stage in stages_data.get('stages', []):
                stage_name = stage.get('name')
                stage_status = stage.get('status')

                if debug:
                    print(f"    - {stage_name}: {stage_status}")

                if stage_status in ['FAILED', 'FAILURE']:
                    failed_stages.append(stage_name)

            if failed_stages:
                return failed_stages
    except Exception as e:
        if debug:
            print(f"  wfapi method failed: {type(e).__name__}: {e}")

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
                        print(f"    Child build found: {child_job} #{child_num}")
    except Exception as e:
        if debug:
            print(f"  Child build discovery failed for #{build_num}: {type(e).__name__}: {e}")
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


def format_filter_summary(filters, stage_filters):
    """Build a human-readable summary of active parameter and stage filters"""
    parts = []
    if filters:
        parts.append(', '.join(f"{k}={v}" for k, v in filters.items()))
    if stage_filters:
        parts.append(" | ".join(f"Failed Stage: {s}" for s in stage_filters))
    return ' | '.join(parts) if parts else None


def get_builds(server, job_name, limit=None, filter_params=None, failed_stages_filter=None,
               include_children=False, debug=False, quiet_mode=False):
    """Get builds for a single job, optionally filtered by parameters and/or failed stages

    Args:
        failed_stages_filter: List of failed stage names to filter by (case-insensitive
                              substring match, OR logic). Builds that did not fail at any
                              matching stage are excluded.
        include_children: If True, also fetch builds triggered by each build of this job
                          (child jobs, one level deep). Filters apply to child builds too.
        quiet_mode: If True, suppress normal output (used when orchestrating multiple jobs)
        debug: If True, show extra debug information

    Raises:
        jenkins.JenkinsException: If the job cannot be accessed (bad path, no permission, ...)
    """
    job_info = server.get_job_info(job_name, depth=1)

    if not quiet_mode:
        print(f"Job Name: {job_info['name']}")
        print(f"Job URL: {job_info['url']}")
        print(f"Total Builds Available: {len(job_info['builds'])}")

    if limit is not None and limit > 0:
        builds_to_check = job_info['builds'][:limit]
        if not quiet_mode:
            print(f"Build Limit: {limit} (only checking the last {limit} builds)")
    else:
        builds_to_check = job_info['builds']
        if not quiet_mode:
            print(f"Build Limit: None (checking ALL builds)")

    # Parse filter parameters
    filters = parse_filter_params(filter_params)
    filter_summary = format_filter_summary(filters, failed_stages_filter)

    if not quiet_mode:
        if filter_summary:
            print(f"Filters: {filter_summary}")
        else:
            print(f"Filters: None (showing all builds)")
        print("=" * 100)

    filtered_builds = []

    if not quiet_mode:
        if filter_summary:
            print(f"\nFetching build details and filtering by {filter_summary}...")
        else:
            print(f"\nFetching build details (no filters, all builds)...")
        print(f"Processing {len(builds_to_check)} builds...\n")

    # Short display name for tables (last path segment)
    job_display = job_name.rstrip('/').split('/')[-1]

    for idx, build in enumerate(builds_to_check, 1):
        build_num = build['number']

        if not quiet_mode and idx % 10 == 0:
            print(f"Processed {idx}/{len(builds_to_check)} builds...")

        try:
            build_info = server.get_build_info(job_name, build_num)
            parameters = get_build_parameters(build_info)

            if debug:
                print(f"  Build #{build_num}: status={build_info['result']}, params={list(parameters.keys())}")

            # Check if build matches filters
            if matches_filter(parameters, filters):
                failed_stages = []
                status = build_info['result'] or 'RUNNING'

                if status == 'FAILURE':
                    failed_stages = get_failed_stages(server, job_name, build_num, debug=debug)

                # Check if build matches the failed-stage filter
                if matches_failed_stage_filter(failed_stages, failed_stages_filter):
                    filtered_builds.append({
                        'job': job_name,
                        'job_display': job_display,
                        'parent_job': None,
                        'parent_number': None,
                        'parent_timestamp': build_info['timestamp'],
                        'number': build_num,
                        'status': status,
                        'building': build_info['building'],
                        'timestamp': build_info['timestamp'],
                        'duration': build_info['duration'],
                        'url': build_info['url'],
                        'parameters': parameters,
                        'failed_stages': failed_stages
                    })

            # Fetch child builds (jobs triggered by this build) even when the
            # parent itself was filtered out - children are independent rows
            if include_children:
                for child_job, child_num in get_triggered_builds(server, job_name, build_num, debug=debug):
                    try:
                        child_info = server.get_build_info(child_job, child_num)
                        child_params = get_build_parameters(child_info)

                        if not matches_filter(child_params, filters):
                            continue

                        child_status = child_info['result'] or 'RUNNING'
                        child_failed_stages = []
                        if child_status == 'FAILURE':
                            child_failed_stages = get_failed_stages(server, child_job, child_num, debug=debug)

                        if not matches_failed_stage_filter(child_failed_stages, failed_stages_filter):
                            continue

                        filtered_builds.append({
                            'job': child_job,
                            'job_display': child_job.rstrip('/').split('/')[-1],
                            'parent_job': job_name,
                            'parent_number': build_num,
                            'parent_timestamp': build_info['timestamp'],
                            'number': child_num,
                            'status': child_status,
                            'building': child_info['building'],
                            'timestamp': child_info['timestamp'],
                            'duration': child_info['duration'],
                            'url': child_info['url'],
                            'parameters': child_params,
                            'failed_stages': child_failed_stages
                        })

                    except Exception as e:
                        if debug:
                            print(f"  Error fetching child build {child_job} #{child_num}: {e}")
                        continue

        except Exception as e:
            if not quiet_mode:
                print(f"Error fetching build #{build_num}: {e}")
            if debug:
                import traceback
                traceback.print_exc()
            continue

    if not quiet_mode:
        if filter_summary:
            print(f"\nCompleted! Found {len(filtered_builds)} builds matching filters: {filter_summary}")
        else:
            print(f"\nCompleted! Found {len(filtered_builds)} builds")
        print("=" * 100)

    return filtered_builds


def get_all_builds(server, jobs, limit=None, filter_params=None, failed_stages_filter=None,
                   include_children=False, debug=False, quiet_mode=False):
    """Fetch builds for multiple jobs and merge them into a single list

    Per-job failures (bad path, no permission, ...) are collected instead of
    aborting the whole run, so healthy jobs are still monitored.

    When include_children is True, builds triggered by each watched job's builds
    are fetched too and kept grouped right below their parent build.

    Args:
        jobs: List of job paths to fetch

    Returns:
        Tuple of (builds, job_errors) where job_errors is a list of (job, error_message)
    """
    all_builds = []
    job_errors = []

    if not quiet_mode:
        print(f"\nFetching builds for {len(jobs)} job(s)...")

    for job_name in jobs:
        if not quiet_mode:
            print(f"\n--- Job: {job_name} ---")
        try:
            builds = get_builds(server, job_name, limit=limit, filter_params=filter_params,
                                failed_stages_filter=failed_stages_filter,
                                include_children=include_children, debug=debug,
                                quiet_mode=True)
            if not quiet_mode:
                print(f"Found {len(builds)} build(s) matching filters")
            all_builds.extend(builds)
        except Exception as e:
            job_errors.append((job_name, f"{type(e).__name__}: {e}"))

    # Sort newest-first, keeping child builds grouped directly below their
    # parent build (parents sorted by start time desc, children by start time asc)
    all_builds.sort(key=lambda b: (
        -b.get('parent_timestamp', b.get('timestamp', 0)),
        0 if b.get('parent_number') is None else 1,
        b.get('timestamp', 0)
    ))
    return all_builds, job_errors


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


def display_filtered_builds(builds, last_builds=None, watch_mode=False):
    """Display the filtered builds in a readable format"""
    if not builds:
        print("\nNo builds found matching the specified filters.")
        return

    # Detect new builds in watch mode (keyed on job + build number, since
    # build numbers are only unique within a job)
    new_build_keys = set()
    if watch_mode and last_builds:
        current_keys = {(b.get('job'), b['number']) for b in builds}
        last_keys = {(b.get('job'), b['number']) for b in last_builds}
        new_build_keys = current_keys - last_keys

    # Header
    if watch_mode:
        header = f"\n{'NEW':<4} {'#':<8} {'Job':<20} {'Parent':<20} {'Status':<12} {'Test Env':<20} {'Cluster Type':<20} {'Failed Stage':<30} {'Started':<20} {'Duration':<12} {'URL'}"
        separator = "-" * 220
    else:
        header = f"\n{'#':<8} {'Job':<20} {'Parent':<20} {'Status':<12} {'Test Env':<20} {'Cluster Type':<20} {'Failed Stage':<30} {'Started':<20} {'Duration':<12} {'URL'}"
        separator = "-" * 220

    print(header)
    print(separator)

    for build in builds:
        build_num = build['number']
        status = build['status']
        timestamp = datetime.fromtimestamp(build['timestamp'] / 1000)
        started = timestamp.strftime('%Y-%m-%d %H:%M:%S')
        duration = f"{build['duration'] / 1000:.2f}s" if build['duration'] else "N/A"
        url = build['url']

        params = build['parameters']
        test_env = params.get('TEST_ENVIRONMENT', 'N/A')
        cluster_type = params.get('CLUSTER_TYPE', 'N/A')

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
        if len(str(test_env)) > 18:
            test_env = str(test_env)[:15] + "..."
        if len(str(cluster_type)) > 18:
            cluster_type = str(cluster_type)[:15] + "..."
        if len(failed_stage_str) > 28:
            failed_stage_str = failed_stage_str[:25] + "..."

        # Format the line
        if watch_mode:
            new_indicator = f"{Colors.CYAN}NEW{Colors.RESET}" if (build.get('job'), build_num) in new_build_keys else "   "
            line = f"{new_indicator:<4} {build_num:<8} {job_display:<20} {parent_str:<20} {status:<12} {test_env:<20} {cluster_type:<20} {failed_stage_str:<30} {started:<20} {duration:<12} {url}"
        else:
            line = f"{build_num:<8} {job_display:<20} {parent_str:<20} {status:<12} {test_env:<20} {cluster_type:<20} {failed_stage_str:<30} {started:<20} {duration:<12} {url}"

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
    sep_len = 220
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
            print("\n" + "=" * 220)
            print(f"{Colors.RED}{Colors.BOLD}FAILED BUILDS DETAILS:{Colors.RESET}")
            print("-" * 220)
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
                print(f"  Test Environment: {params.get('TEST_ENVIRONMENT', 'N/A')}")
                print(f"  Cluster Type: {params.get('CLUSTER_TYPE', 'N/A')}")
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


def save_to_csv(builds, filename="jenkins_builds_status.csv", debug=False):
    """Save the filtered builds to a CSV file"""
    try:
        with open(filename, 'w', newline='') as f:
            if not builds:
                return

            param_keys = set()
            for build in builds:
                param_keys.update(build['parameters'].keys())

            fieldnames = ['job', 'parent_job', 'parent_number', 'number', 'status', 'building', 'timestamp', 'started_datetime',
                         'duration_seconds', 'url', 'test_environment', 'cluster_type', 'failed_stages']

            other_params = sorted(param_keys - {'TEST_ENVIRONMENT', 'CLUSTER_TYPE', 'MY_JOB_PARAMETER'})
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
                    'test_environment': params.get('TEST_ENVIRONMENT', ''),
                    'cluster_type': params.get('CLUSTER_TYPE', ''),
                    'failed_stages': ', '.join(failed_stages) if failed_stages else '',
                }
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
               include_children=False):
    """Show the watch mode introduction header"""
    print(f"{Colors.BOLD}JENKINS BUILD MONITOR - WATCH MODE{Colors.RESET}")
    print(f"Jenkins: {version}")
    print(f"User: {user_info['fullName']}")

    if len(jobs) == 1:
        print(f"Job: {jobs[0]}")
    else:
        print(f"Jobs ({len(jobs)}):")
        for job in jobs:
            print(f"  - {job}")

    # Build limit info
    if limit:
        print(f"Showing: Last {limit} builds per job")
    else:
        print(f"Showing: All builds")

    if include_children:
        print(f"Child Jobs: Included (builds triggered by the watched jobs)")

    # Filter info
    filters = parse_filter_params(filter_params)
    filter_summary = format_filter_summary(filters, failed_stages_filter)
    if filter_summary:
        print(f"Filters: {filter_summary}")
    else:
        print(f"Filters: None (showing all builds)")

def show_iteration_header(iteration, refresh_status):
    current_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"{Colors.BOLD}JENKINS BUILD MONITOR{Colors.RESET} | Last updated: {current_time} | Iteration: {iteration} | {refresh_status.get_status_display()}")
    print("=" * 160)



@click.command()
@click.option('--url', default='https://jenkins.example.com',
              envvar='JENKINS_URL', help='Jenkins server URL')
@click.option('--job', 'jobs', multiple=True, required=True,
              envvar='JENKINS_JOB',
              help='Jenkins job path to monitor. Can be used multiple times to watch several jobs at once '
                   '(e.g., --job team/pipelineA --job team/pipelineB). The JENKINS_JOB env var also '
                   'supports comma-separated job paths.')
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
@click.option('--include-children', '-c', is_flag=True,
              help='Also fetch builds triggered by each build of the watched jobs (child jobs, one '
                   'level deep), e.g. install-cluster jobs triggered by a matrix run. Child builds '
                   'are shown grouped under their parent and filters apply to them too.')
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
def main(url, jobs, user, token, limit, filter_params, failed_stage_filter, include_children, watch, interval, no_verify_ssl, save, json_file, csv_file, debug):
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
    """
    try:
        # Convert limit
        build_limit = limit if limit > 0 else None

        # Normalize the job list: split comma-separated entries (e.g. from
        # JENKINS_JOB="jobA,jobB") while keeping multiple --job flags
        job_list = []
        for j in jobs:
            job_list.extend(part.strip() for part in j.split(',') if part.strip())
        if not job_list:
            click.echo(f"{Colors.RED}Error: at least one --job is required{Colors.RESET}", err=True)
            sys.exit(1)

        # Connect to Jenkins
        server = jenkins.Jenkins(url, username=user, password=token)
        server._session.verify = not no_verify_ssl

        # Verify connection
        jenkins_user = server.get_whoami()
        version = server.get_version()

        if watch:
            # Watch mode
            show_intro(jenkins_user, version, job_list, build_limit, filter_params, failed_stage_filter,
                       include_children)

            print(f"Refresh interval: {interval} seconds")
            if no_verify_ssl:
                print(f"{Colors.YELLOW}WARNING: SSL verification disabled{Colors.RESET}")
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
                        builds, job_errors = get_all_builds(server, job_list, limit=build_limit,
                                                            filter_params=filter_params,
                                                            failed_stages_filter=failed_stage_filter,
                                                            include_children=include_children,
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
                                   failed_stage_filter, include_children)

                    # Update header with final status
                    # Move cursor up to overwrite the header line
                    sys.stdout.write('\033[F' * 2)  # Move up 2 lines (header + separator)
                    sys.stdout.flush()
                    show_iteration_header(iteration, refresh_status)

                    # Warn about jobs that could not be fetched (others still monitored)
                    for job_name, err in job_errors:
                        print(f"{Colors.YELLOW}{Icons.WARNING} Job {job_name}: {err} - skipped{Colors.RESET}")

                    # Display results
                    display_filtered_builds(builds, last_builds=last_builds, watch_mode=True)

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

            if len(job_list) == 1:
                print(f"Job: {job_list[0]}")
            else:
                print(f"Jobs ({len(job_list)}):")
                for job_name in job_list:
                    print(f"  - {job_name}")

            if include_children:
                print(f"Child Jobs: Included (builds triggered by the watched jobs)")

            if build_limit:
                print(f"Configuration: Checking last {build_limit} builds per job (use --limit=0 for all builds)")
            else:
                print(f"Configuration: Checking ALL builds")

            filter_summary = format_filter_summary(parse_filter_params(filter_params), failed_stage_filter)
            if filter_summary:
                print(f"Filters: {filter_summary}")
            else:
                print(f"Filters: None (showing all builds)")

            if no_verify_ssl:
                print(f"{Colors.YELLOW}WARNING: SSL verification disabled{Colors.RESET}")

            if debug:
                print(f"{Colors.CYAN}DEBUG MODE ENABLED{Colors.RESET}")

            print("=" * 100)

            # Get builds from all jobs
            builds, job_errors = get_all_builds(server, job_list, limit=build_limit,
                                                filter_params=filter_params,
                                                failed_stages_filter=failed_stage_filter,
                                                include_children=include_children,
                                                debug=debug, quiet_mode=False)

            # Warn about jobs that could not be fetched
            for job_name, err in job_errors:
                print(f"{Colors.YELLOW}{Icons.WARNING} Job {job_name}: {err} - skipped{Colors.RESET}")

            # Display results
            display_filtered_builds(builds, watch_mode=False)

            # Save to files
            if save and builds:
                save_to_json(builds, json_file, debug=debug)
                save_to_csv(builds, csv_file, debug=debug)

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
