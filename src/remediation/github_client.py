"""GitHub Pull Request & Escalation Issue Client for DriftOps.

Formats executive audit reports and dispatches automated remediation actions
(Auto-Merged PR, Assist Review PR, or High-Priority Escalation Issue) via
GitHub REST API or safe offline dry-run simulation.

Project ID: F26-176-DriftOps
Module: src/remediation/github_client.py
"""

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from src.config import get_settings
from src.remediation.git_ops import GitPatchResult


@dataclass
class RemediationActionResult:
    """Structured outcome of a GitHub PR or Issue remediation dispatch."""

    action_type: str
    tier: str
    title: str
    body_markdown: str
    html_url: str
    branch_name: Optional[str]
    dry_run: bool
    auto_merged: bool = False
    labels: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Convert remediation result to a dictionary."""
        return asdict(self)


def _resolve_model_name(
    pipeline_result: Dict[str, Any],
    git_patch: Optional[GitPatchResult] = None,
) -> str:
    """Extract a readable model name from pipeline result or Git patch metadata."""
    model_name = pipeline_result.get("model_name")
    if model_name:
        return str(model_name)
    if git_patch and git_patch.target_file:
        return Path(git_patch.target_file).stem
    return "target_model"


def build_audit_markdown(
    pipeline_result: Dict[str, Any],
    git_patch: Optional[GitPatchResult] = None,
) -> str:
    """Build an executive-ready Markdown audit report for PRs and Escalation Issues.

    Includes:
    - Drift Class, Target Model, and Branch metadata
    - Verification Metrics Table (C_AST breakdown, Sandbox Execution, AST Rules, Risk Score)
    - Safety Gate & Override Reasons
    - Fenced unified diff block (when available)

    Args:
        pipeline_result: Structured output dictionary from run_drift_repair_pipeline.
        git_patch: Optional GitPatchResult with branch and unified diff metadata.

    Returns:
        Formatted GitHub-flavored Markdown string.
    """
    failure_class = str(pipeline_result.get("failure_class", "unknown_drift"))
    model_name = _resolve_model_name(pipeline_result, git_patch)
    tier = str(pipeline_result.get("tier", "TIER_3_FALLBACK"))

    c_ast = float(pipeline_result.get("c_ast", 0.0))
    s_name = float(pipeline_result.get("s_name", 0.0))
    t_compat = float(pipeline_result.get("t_compat", 0.0))
    i_catalog = float(pipeline_result.get("i_catalog", 0.0))

    tests_passed = int(pipeline_result.get("tests_passed", 0))
    tests_total = int(pipeline_result.get("tests_total", 0))
    f_tests = float(pipeline_result.get("f_tests", 1.0))

    ast_rule_valid = bool(pipeline_result.get("ast_rule_valid", False))
    ast_status = "PASS" if ast_rule_valid else "FAIL"

    risk_score = float(pipeline_result.get("risk_score", 1.0))
    d_impact = float(pipeline_result.get("d_impact", 0.0))
    u_ast = float(pipeline_result.get("u_ast", 0.0))
    t_risk = float(pipeline_result.get("t_risk", 1.0 - t_compat))
    reasons: List[str] = list(pipeline_result.get("reasons") or [])

    lines: List[str] = [
        "## DriftOps Autonomous Remediation Audit Report",
        "",
        f"- **Execution Tier:** `{tier}`",
        f"- **Drift Class:** `{failure_class}`",
        f"- **Target Model:** `{model_name}`",
    ]

    if git_patch:
        lines.append(f"- **Target File:** `{git_patch.target_file}`")
        lines.append(f"- **Fix Branch:** `{git_patch.branch_name}`")
        if git_patch.commit_sha:
            lines.append(f"- **Commit SHA:** `{git_patch.commit_sha}`")

    lines.extend([
        "",
        "### Verification & Risk Gate Metrics",
        "",
        "| Metric | Value | Breakdown / Details |",
        "| :--- | :--- | :--- |",
        f"| **Structural Confidence (`C_AST`)** | `{c_ast:.2f}` | `S_name={s_name:.2f}`, `T_compat={t_compat:.2f}`, `I_catalog={i_catalog:.2f}` |",
        f"| **Sandbox Execution (`F_tests`)** | `{f_tests:.2f}` | Tests Passed: `{tests_passed} / {tests_total}` |",
        f"| **AST Rules Status** | `{ast_status}` | Deterministic SQL safety & clause invariance check |",
        f"| **Composite Risk Score (`R`)** | `{risk_score:.2f}` | `0.4*D_impact + 0.4*U_ast + 0.2*T_risk`: `D_impact={d_impact:.2f}`, `U_ast={u_ast:.2f}`, `T_risk={t_risk:.2f}` |",
        "",
    ])

    if reasons:
        lines.append("### Safety Gate & Routing Reasons")
        lines.append("")
        for reason in reasons:
            lines.append(f"- {reason}")
        lines.append("")

    if git_patch and git_patch.unified_diff:
        lines.extend([
            "### Proposed SQL Patch Diff",
            "",
            "```diff",
            git_patch.unified_diff.rstrip("\n"),
            "```",
            "",
        ])
    elif pipeline_result.get("patched_sql"):
        lines.extend([
            "### SQL Context",
            "",
            "```sql",
            str(pipeline_result["patched_sql"]).strip(),
            "```",
            "",
        ])

    return "\n".join(lines)


def execute_github_remediation(
    pipeline_result: Dict[str, Any],
    git_patch: Optional[GitPatchResult] = None,
    dry_run: bool = True,
    github_token: Optional[str] = None,
    repo: Optional[str] = None,
) -> RemediationActionResult:
    """Dispatch the GitHub remediation action (PR or Escalation Issue) for a pipeline run.

    Routing logic based on pipeline_result["tier"]:
    - TIER_1_AUTO_FIX: Opens PR labeled 'driftops-auto-fix' with auto_merged=True (action_type='PR_AUTO_MERGED').
    - TIER_2_ASSIST: Opens PR labeled 'driftops-assist-review' (action_type='PR_ASSIST_OPENED'),
      or an Issue (action_type='ISSUE_ASSIST_REQUESTED') when there is no patch diff to propose.
    - TIER_3_FALLBACK: Opens Issue labeled 'driftops-escalation' (action_type='ISSUE_ESCALATED').

    Args:
        pipeline_result: Structured output dictionary from run_drift_repair_pipeline.
        git_patch: Optional GitPatchResult from apply_sql_patch_to_branch.
        dry_run: When True (or when no valid GitHub token is present), simulates the GitHub action
                 offline without making external API requests.
        github_token: Optional override GitHub Personal Access Token / App token.
        repo: Optional override target repository in 'owner/repo' format.

    Returns:
        RemediationActionResult summarizing the PR or Issue dispatched.
    """
    settings = get_settings()
    target_repo = repo or settings.github_repo
    base_branch = settings.github_base_branch
    resolved_token = github_token if github_token is not None else settings.github_token
    if resolved_token == "mock_token":
        resolved_token = None

    tier = str(pipeline_result.get("tier", "TIER_3_FALLBACK"))
    failure_class = str(pipeline_result.get("failure_class", "schema_drift"))
    model_name = _resolve_model_name(pipeline_result, git_patch)
    branch_name = git_patch.branch_name if git_patch else None
    body_markdown = build_audit_markdown(pipeline_result, git_patch=git_patch)

    if tier == "TIER_1_AUTO_FIX":
        action_type = "PR_AUTO_MERGED"
        auto_merged = True
        labels = ["driftops-auto-fix"]
        title = f"[DriftOps Auto-Fix] Repair {failure_class} in {model_name}"
        api_endpoint = f"https://api.github.com/repos/{target_repo}/pulls"
        simulated_url = f"https://github.com/{target_repo}/pull/101"
        payload: Dict[str, Any] = {
            "title": title,
            "body": body_markdown,
            "head": branch_name or f"driftops/fix-{model_name}",
            "base": base_branch,
            "labels": labels,
            "auto_merged": True,
        }
    elif tier == "TIER_2_ASSIST" and not (git_patch and git_patch.unified_diff):
        # Tier 2 with no automated patch (e.g. nullability loosened with no
        # engineer-chosen default): there is no branch to open a PR from, so
        # request review through an Issue instead.
        action_type = "ISSUE_ASSIST_REQUESTED"
        auto_merged = False
        labels = ["driftops-assist-review"]
        title = f"[DriftOps Assist] Human decision needed for {failure_class} in {model_name}"
        api_endpoint = f"https://api.github.com/repos/{target_repo}/issues"
        simulated_url = f"https://github.com/{target_repo}/issues/103"
        payload = {
            "title": title,
            "body": body_markdown,
            "labels": labels,
        }
    elif tier == "TIER_2_ASSIST":
        action_type = "PR_ASSIST_OPENED"
        auto_merged = False
        labels = ["driftops-assist-review"]
        title = f"[DriftOps Assist] Review repair for {failure_class} in {model_name}"
        api_endpoint = f"https://api.github.com/repos/{target_repo}/pulls"
        simulated_url = f"https://github.com/{target_repo}/pull/101"
        payload = {
            "title": title,
            "body": body_markdown,
            "head": branch_name or f"driftops/fix-{model_name}",
            "base": base_branch,
            "labels": labels,
            "auto_merged": False,
        }
    else:
        action_type = "ISSUE_ESCALATED"
        auto_merged = False
        labels = ["driftops-escalation"]
        title = f"[DriftOps Escalation] Manual investigation needed for {failure_class} in {model_name}"
        api_endpoint = f"https://api.github.com/repos/{target_repo}/issues"
        simulated_url = f"https://github.com/{target_repo}/issues/102"
        payload = {
            "title": title,
            "body": body_markdown,
            "labels": labels,
        }

    # Offline simulation when dry_run is enabled or no authentication token exists
    if dry_run or not resolved_token:
        return RemediationActionResult(
            action_type=action_type,
            tier=tier,
            title=title,
            body_markdown=body_markdown,
            html_url=simulated_url,
            branch_name=branch_name,
            dry_run=True,
            auto_merged=auto_merged,
            labels=labels,
        )

    headers = {
        "Authorization": f"Bearer {resolved_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    response = httpx.post(
        api_endpoint,
        json=payload,
        headers=headers,
        timeout=15.0,
    )
    response.raise_for_status()
    resp_json = response.json()
    real_html_url = str(resp_json.get("html_url") or simulated_url)

    return RemediationActionResult(
        action_type=action_type,
        tier=tier,
        title=title,
        body_markdown=body_markdown,
        html_url=real_html_url,
        branch_name=branch_name,
        dry_run=False,
        auto_merged=auto_merged,
        labels=labels,
    )
