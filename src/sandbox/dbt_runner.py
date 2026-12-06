"""dbt Execution Harness and Test Log Parser for DriftOps.

Executes dbt test suites against ephemeral sandbox databases and computes
the empirical test failure ratio F_tests = failed_tests / total_tests.
Fails closed: no results, a crashed dbt run, or skipped tests never yield F_tests = 0.

Project ID: F26-176-DriftOps
Module: src/sandbox/dbt_runner.py
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional


# Statuses that count as a passing assertion. "warn" is dbt's non-blocking
# severity, so it does not fail the gate, but it is reported separately.
_PASS_STATUSES = {"pass", "success"}
_WARN_STATUSES = {"warn"}
# Everything else that dbt can report for a test (fail, error, skipped,
# runtime error, ...) counts against the patch. A skipped test was not
# verified, so it cannot be treated as passing.


def parse_dbt_run_results(
    run_results_data: Optional[Dict[str, Any]] = None,
    log_lines: Optional[List[str]] = None,
    returncode: Optional[int] = None,
) -> Dict[str, Any]:
    """Extract test execution metrics and calculate F_tests.

    Fail-closed rules (the gate must never pass on missing evidence):
    - If no test results can be found (total == 0), F_tests = 1.0.
    - If dbt exited non-zero but no failing test was recorded (crash,
      compile error, profile error), F_tests = 1.0.
    - Skipped / errored / unknown statuses count as failures.

    Args:
        run_results_data: Parsed dictionary from target/run_results.json.
        log_lines: Captured standard output and error lines from dbt run.
        returncode: dbt process exit code, if known.

    Returns:
        Dictionary with f_tests, total, passed, failed, warned counts and
        a verified flag (True only when real test results were parsed and
        dbt did not crash).
    """
    total = 0
    passed = 0
    failed = 0
    warned = 0

    # 1. Structured parsing from run_results.json
    if run_results_data and run_results_data.get("results"):
        results = run_results_data.get("results", [])
        total = len(results)
        for r in results:
            status = str(r.get("status", "")).lower()
            if status in _PASS_STATUSES:
                passed += 1
            elif status in _WARN_STATUSES:
                warned += 1
            else:
                failed += 1

    # 2. Fallback: parse the dbt summary line from CLI output
    #    e.g. "Done. PASS=3 WARN=0 ERROR=1 SKIP=0 TOTAL=4"
    if total == 0 and log_lines:
        for line in reversed(log_lines):
            if "TOTAL=" not in line:
                continue
            counts = {k: int(v) for k, v in re.findall(r"\b([A-Z_]+)=(\d+)", line)}
            if "TOTAL" in counts:
                total = counts["TOTAL"]
                passed = counts.get("PASS", 0)
                warned = counts.get("WARN", 0)
                failed = total - passed - warned
                break

    crashed = returncode is not None and returncode != 0 and failed == 0
    verified = total > 0 and not crashed

    if not verified:
        f_tests = 1.0
    else:
        f_tests = round(failed / total, 4)

    return {
        "f_tests": f_tests,
        "total": total,
        "passed": passed,
        "failed": failed,
        "warned": warned,
        "verified": verified,
    }


def run_dbt_tests(
    target_config: Dict[str, Any],
    project_dir: str = "testbed",
    select: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute dbt test against an ephemeral sandbox target database.

    Args:
        target_config: Connection dictionary containing host, port, user, password, dbname.
        project_dir: Root directory of target dbt-core project (default: "testbed").
        select: Optional model or tag selection string for dbt test.

    Returns:
        Structured test result dictionary:
        {
            "f_tests": float,
            "total": int,
            "passed": int,
            "failed": int,
            "logs": list[str]
        }
    """
    env = os.environ.copy()
    env["POSTGRES_HOST"] = str(target_config.get("host", "localhost"))
    env["POSTGRES_PORT"] = str(target_config.get("port", 5432))
    env["POSTGRES_USER"] = str(target_config.get("user", "postgres"))
    env["POSTGRES_PASSWORD"] = str(target_config.get("password", "postgres"))
    env["POSTGRES_DB"] = str(target_config.get("dbname", "shadow_db"))

    proj_path = Path(project_dir).resolve()
    cmd = [
        sys.executable,
        "-m",
        "dbt.cli.main",
        "test",
        "--project-dir",
        str(proj_path),
        "--profiles-dir",
        str(proj_path),
    ]

    if select:
        cmd.extend(["--select", select])

    # Remove artifacts from any previous run so a crashed run can never be
    # scored with stale results.
    run_results_path = proj_path / "target" / "run_results.json"
    try:
        run_results_path.unlink()
    except FileNotFoundError:
        pass

    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    logs: List[str] = proc.stdout.splitlines() + proc.stderr.splitlines()

    # Parse target/run_results.json (written by this run only)
    run_results_json: Optional[Dict[str, Any]] = None

    if run_results_path.exists():
        try:
            with open(run_results_path, "r", encoding="utf-8") as f:
                run_results_json = json.load(f)
        except Exception:
            run_results_json = None

    metrics = parse_dbt_run_results(
        run_results_data=run_results_json,
        log_lines=logs,
        returncode=proc.returncode,
    )

    return {
        "f_tests": metrics["f_tests"],
        "total": metrics["total"],
        "passed": metrics["passed"],
        "failed": metrics["failed"],
        "warned": metrics["warned"],
        "verified": metrics["verified"],
        "returncode": proc.returncode,
        "logs": logs,
    }
