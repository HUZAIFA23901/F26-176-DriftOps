"""Remediation Module: Automated Git Patching, Branch Management, and PR Dispatching.

Responsible for:
- Generating unified SQL diffs for auditability
- Creating isolated Git branches and committing verified SQL repairs
- Dispatching GitHub Pull Requests and Escalation Issues based on Decision Tiers

Project ID: F26-176-DriftOps
Module: src/remediation/__init__.py
"""

from src.remediation.git_ops import (
    GitPatchResult,
    apply_sql_patch_to_branch,
    generate_unified_diff,
)
from src.remediation.github_client import (
    RemediationActionResult,
    build_audit_markdown,
    execute_github_remediation,
)

__all__ = [
    "GitPatchResult",
    "generate_unified_diff",
    "apply_sql_patch_to_branch",
    "RemediationActionResult",
    "build_audit_markdown",
    "execute_github_remediation",
]
