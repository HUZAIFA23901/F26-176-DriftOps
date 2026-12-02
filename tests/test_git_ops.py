"""Unit test suite for DriftOps Git Patch & Branch Manager (src/remediation/git_ops.py).

Verifies:
1. Unified diff generation highlighting removed (-) and added (+) SQL lines.
2. Safe dry_run=True simulation without mutating files or Git repository state.
3. End-to-end branch creation, file patching, commit generation, SHA capture,
   and clean restoration of the original branch inside an isolated temporary Git repository.

Project ID: F26-176-DriftOps
Module: tests/test_git_ops.py
"""

from pathlib import Path
import re
import subprocess

import pytest

from src.remediation import (
    GitPatchResult,
    apply_sql_patch_to_branch,
    generate_unified_diff,
)


def _git(args: list[str], cwd: Path) -> str:
    """Run a git command in an isolated test repository."""
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return (proc.stdout or "").strip()


@pytest.fixture
def temp_git_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    """Create an isolated temporary Git repo with an initial commit on main/master."""
    repo_dir = tmp_path / "driftops_test_repo"
    models_dir = repo_dir / "testbed" / "models"
    models_dir.mkdir(parents=True, exist_ok=True)

    _git(["init"], cwd=repo_dir)
    _git(["config", "user.name", "DriftOps Bot"], cwd=repo_dir)
    _git(["config", "user.email", "driftops@example.com"], cwd=repo_dir)

    initial_sql = (
        "SELECT\n"
        "    id AS customer_id,\n"
        "    customer_phone,\n"
        "    email\n"
        "FROM raw.raw_customers\n"
    )
    model_file = models_dir / "stg_customers.sql"
    model_file.write_text(initial_sql, encoding="utf-8")

    _git(["add", "testbed/models/stg_customers.sql"], cwd=repo_dir)
    _git(["commit", "-m", "chore: initial dbt model baseline"], cwd=repo_dir)

    orig_branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir)
    return repo_dir, model_file, orig_branch


# ==============================================================================
# 1. Unified Diff Tests
# ==============================================================================

def test_generate_unified_diff_highlights_changes():
    """Verify generate_unified_diff produces accurate Git-style unified diffs."""
    old_sql = (
        "SELECT\n"
        "    id AS customer_id,\n"
        "    customer_phone,\n"
        "    email\n"
        "FROM raw.raw_customers\n"
    )
    new_sql = (
        "SELECT\n"
        "    id AS customer_id,\n"
        "    contact_number AS customer_phone,\n"
        "    email\n"
        "FROM raw.raw_customers\n"
    )

    diff = generate_unified_diff(
        old_sql=old_sql,
        new_sql=new_sql,
        file_path="testbed/models/stg_customers.sql",
    )

    assert "--- a/testbed/models/stg_customers.sql" in diff
    assert "+++ b/testbed/models/stg_customers.sql" in diff
    assert "-    customer_phone," in diff
    assert "+    contact_number AS customer_phone," in diff


def test_generate_unified_diff_identical_returns_empty():
    """Verify identical SQL produces an empty unified diff string."""
    sql = "SELECT id, email FROM raw.raw_customers\n"
    assert generate_unified_diff(sql, sql, "testbed/models/stg_customers.sql") == ""


# ==============================================================================
# 2. Dry-Run Simulation Tests
# ==============================================================================

def test_apply_sql_patch_dry_run_does_not_mutate_repo(temp_git_repo):
    """Verify dry_run=True generates branch metadata & diff without touching files or Git."""
    repo_dir, model_file, orig_branch = temp_git_repo
    old_sql = model_file.read_text(encoding="utf-8")
    patched_sql = old_sql.replace("customer_phone", "contact_number AS customer_phone")
    initial_sha = _git(["rev-parse", "HEAD"], cwd=repo_dir)

    result = apply_sql_patch_to_branch(
        model_name="stg_customers",
        old_sql=old_sql,
        patched_sql=patched_sql,
        failure_class="column_rename",
        models_dir="testbed/models",
        repo_dir=str(repo_dir),
        dry_run=True,
    )

    assert isinstance(result, GitPatchResult)
    assert re.match(r"^driftops/fix-stg_customers-column_rename-[0-9a-f]{8}$", result.branch_name)
    assert result.target_file == "testbed/models/stg_customers.sql"
    assert result.dry_run is True
    assert result.committed is False
    assert result.commit_sha is None
    assert "-    customer_phone," in result.unified_diff
    assert "+    contact_number AS customer_phone," in result.unified_diff

    # Confirm no file mutation, no branch creation, and no commit occurred
    assert model_file.read_text(encoding="utf-8") == old_sql
    assert _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir) == orig_branch
    assert _git(["rev-parse", "HEAD"], cwd=repo_dir) == initial_sha
    branches = _git(["branch", "--list"], cwd=repo_dir)
    assert result.branch_name not in branches


# ==============================================================================
# 3. Real Git Branch & Commit Execution Tests
# ==============================================================================

def test_apply_sql_patch_creates_branch_commits_and_restores(temp_git_repo):
    """Verify dry_run=False creates branch, writes SQL, commits, captures SHA, and restores HEAD."""
    repo_dir, model_file, orig_branch = temp_git_repo
    old_sql = model_file.read_text(encoding="utf-8")
    patched_sql = (
        "SELECT\n"
        "    id AS customer_id,\n"
        "    contact_number AS customer_phone,\n"
        "    email\n"
        "FROM raw.raw_customers\n"
    )
    orig_head_sha = _git(["rev-parse", "HEAD"], cwd=repo_dir)

    result = apply_sql_patch_to_branch(
        model_name="stg_customers",
        old_sql=old_sql,
        patched_sql=patched_sql,
        failure_class="column_rename",
        models_dir="testbed/models",
        repo_dir=str(repo_dir),
        dry_run=False,
    )

    assert result.dry_run is False
    assert result.committed is True
    assert result.commit_sha is not None
    assert len(result.commit_sha) == 40
    assert result.commit_sha != orig_head_sha
    assert result.target_file == "testbed/models/stg_customers.sql"
    assert re.match(r"^driftops/fix-stg_customers-column_rename-[0-9a-f]{8}$", result.branch_name)

    # Confirm original branch and file contents were cleanly restored
    assert _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir) == orig_branch
    assert _git(["rev-parse", "HEAD"], cwd=repo_dir) == orig_head_sha
    assert model_file.read_text(encoding="utf-8") == old_sql

    # Confirm the fix branch exists with the exact commit message and patched file
    branches = _git(["branch", "--list"], cwd=repo_dir)
    assert result.branch_name in branches

    commit_msg = _git(["log", "-1", "--pretty=%s", result.branch_name], cwd=repo_dir)
    assert commit_msg == "fix(driftops): auto-repair column_rename in stg_customers"

    committed_content = _git(
        ["show", f"{result.branch_name}:testbed/models/stg_customers.sql"],
        cwd=repo_dir,
    )
    assert committed_content.strip() == patched_sql.strip()
