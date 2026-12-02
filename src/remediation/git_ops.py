"""Git Patch & Branch Manager for DriftOps.

Handles unified SQL diff generation, isolated branch creation, file patching,
and structured Git commits with safe dry-run simulation support.

Project ID: F26-176-DriftOps
Module: src/remediation/git_ops.py
"""

from dataclasses import asdict, dataclass
import difflib
import hashlib
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Dict, List, Optional


@dataclass
class GitPatchResult:
    """Structured outcome from applying or simulating a SQL patch on a Git branch."""

    branch_name: str
    target_file: str
    unified_diff: str
    committed: bool
    commit_sha: Optional[str]
    dry_run: bool

    def to_dict(self) -> Dict[str, Any]:
        """Convert patch result to a dictionary."""
        return asdict(self)


def _sanitize_ref_segment(value: str) -> str:
    """Sanitize a string for safe inclusion in a Git branch name."""
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", (value or "unknown").strip())
    cleaned = cleaned.strip("-.")
    return cleaned or "unknown"


def _run_git(args: List[str], cwd: Path) -> str:
    """Execute a Git CLI command in cwd and return stripped stdout."""
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        stdout = (proc.stdout or "").strip()
        detail = stderr or stdout or f"exit code {proc.returncode}"
        raise RuntimeError(f"Git command 'git {' '.join(args)}' failed: {detail}")
    return (proc.stdout or "").strip()


def generate_unified_diff(old_sql: str, new_sql: str, file_path: str) -> str:
    """Generate a Git-style unified diff between old_sql and new_sql.

    Args:
        old_sql: Original SQL model contents before repair.
        new_sql: Repaired SQL model contents after AST synthesis.
        file_path: Relative file path used in diff headers (a/... and b/...).

    Returns:
        Unified diff string, or empty string if inputs are identical.
    """
    norm_path = (file_path or "model.sql").replace("\\", "/").lstrip("./")
    old_lines = (old_sql or "").splitlines()
    new_lines = (new_sql or "").splitlines()

    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{norm_path}",
            tofile=f"b/{norm_path}",
            lineterm="",
        )
    )
    if not diff_lines:
        return ""
    return "\n".join(diff_lines) + "\n"


def apply_sql_patch_to_branch(
    model_name: str,
    old_sql: str,
    patched_sql: str,
    failure_class: str,
    models_dir: str = "testbed/models",
    repo_dir: str = ".",
    dry_run: bool = True,
) -> GitPatchResult:
    """Apply a verified SQL patch onto an isolated Git branch (or simulate in dry_run).

    Args:
        model_name: Target dbt model name (with or without .sql extension).
        old_sql: Original broken SQL query.
        patched_sql: Verified repaired SQL query.
        failure_class: Canonical drift taxonomy class identifier.
        models_dir: Directory containing dbt SQL models (relative to repo_dir or absolute).
        repo_dir: Path to the target Git repository root.
        dry_run: When True, simulates diff and branch metadata without mutating files or Git state.

    Returns:
        GitPatchResult detailing the branch name, target file, diff, and commit outcome.
    """
    repo_path = Path(repo_dir).resolve()
    filename = model_name if model_name.endswith(".sql") else f"{model_name}.sql"

    models_path = Path(models_dir)
    if models_path.is_absolute():
        full_target_path = models_path / filename
    else:
        full_target_path = repo_path / models_path / filename

    try:
        rel_target_posix = full_target_path.resolve().relative_to(repo_path).as_posix()
    except ValueError:
        rel_target_posix = os.path.join(models_dir, filename).replace("\\", "/")

    # Construct deterministic standardized branch name:
    # driftops/fix-{model_name}-{failure_class}-{short_hash}
    safe_model = _sanitize_ref_segment(model_name.removesuffix(".sql"))
    safe_class = _sanitize_ref_segment(failure_class)
    digest_input = f"{safe_model}:{safe_class}:{old_sql}:{patched_sql}".encode("utf-8")
    short_hash = hashlib.sha256(digest_input).hexdigest()[:8]
    branch_name = f"driftops/fix-{safe_model}-{safe_class}-{short_hash}"

    unified_diff = generate_unified_diff(
        old_sql=old_sql,
        new_sql=patched_sql,
        file_path=rel_target_posix,
    )

    if dry_run:
        return GitPatchResult(
            branch_name=branch_name,
            target_file=rel_target_posix,
            unified_diff=unified_diff,
            committed=False,
            commit_sha=None,
            dry_run=True,
        )

    # Capture current branch or detached HEAD SHA before switching
    orig_branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_path)
    orig_ref = _run_git(["rev-parse", "HEAD"], cwd=repo_path) if orig_branch == "HEAD" else orig_branch

    committed = False
    commit_sha: Optional[str] = None
    switched_branch = False

    try:
        _run_git(["checkout", "-b", branch_name], cwd=repo_path)
        switched_branch = True

        full_target_path.parent.mkdir(parents=True, exist_ok=True)
        full_target_path.write_text(patched_sql, encoding="utf-8")

        _run_git(["add", rel_target_posix], cwd=repo_path)
        status_output = _run_git(["status", "--porcelain"], cwd=repo_path)

        if status_output:
            commit_msg = f"fix(driftops): auto-repair {failure_class} in {model_name}"
            _run_git(["commit", "-m", commit_msg], cwd=repo_path)
            commit_sha = _run_git(["rev-parse", "HEAD"], cwd=repo_path)
            committed = True
    finally:
        if switched_branch:
            _run_git(["checkout", orig_ref], cwd=repo_path)

    return GitPatchResult(
        branch_name=branch_name,
        target_file=rel_target_posix,
        unified_diff=unified_diff,
        committed=committed,
        commit_sha=commit_sha,
        dry_run=False,
    )
