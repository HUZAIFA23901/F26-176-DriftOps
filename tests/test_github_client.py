"""Unit test suite for DriftOps GitHub PR & Escalation Issue Client.

Verifies:
1. Audit Markdown formatting includes C_AST breakdown, Sandbox F_tests, AST Rules,
   Risk Score, Safety Gate reasons, and fenced unified diff block.
2. Dry-run routing across all 3 Decision Tiers (TIER_1_AUTO_FIX, TIER_2_ASSIST, TIER_3_FALLBACK).
3. Missing token safely falls back to offline simulation mode even if dry_run=False.
4. Live API dispatch path via mocked httpx.post asserting exact endpoints, headers, and payloads.

Project ID: F26-176-DriftOps
Module: tests/test_github_client.py
"""

from unittest.mock import MagicMock, patch

from src.remediation import (
    GitPatchResult,
    RemediationActionResult,
    build_audit_markdown,
    execute_github_remediation,
)


def _sample_patch(branch: str = "driftops/fix-stg_customers-column_rename-a1b2c3d4") -> GitPatchResult:
    """Create a realistic sample GitPatchResult fixture."""
    diff = (
        "--- a/testbed/models/stg_customers.sql\n"
        "+++ b/testbed/models/stg_customers.sql\n"
        "@@ -1,4 +1,4 @@\n"
        " SELECT\n"
        "     id AS customer_id,\n"
        "-    customer_phone,\n"
        "+    contact_number AS customer_phone,\n"
        "     email\n"
    )
    return GitPatchResult(
        branch_name=branch,
        target_file="testbed/models/stg_customers.sql",
        unified_diff=diff,
        committed=False,
        commit_sha=None,
        dry_run=True,
    )


def _sample_pipeline_result(tier: str = "TIER_1_AUTO_FIX") -> dict:
    """Create a realistic sample pipeline result dictionary."""
    if tier == "TIER_1_AUTO_FIX":
        return {
            "failure_class": "column_rename",
            "model_name": "stg_customers",
            "patched_sql": "SELECT id AS customer_id, customer_phone_number AS customer_phone, email FROM raw.raw_customers",
            "c_ast": 0.97,
            "s_name": 0.93,
            "t_compat": 1.0,
            "i_catalog": 1.0,
            "ast_rule_valid": True,
            "f_tests": 0.0,
            "tests_passed": 4,
            "tests_total": 4,
            "d_impact": 0.2891,
            "u_ast": 0.15,
            "t_risk": 0.0,
            "risk_score": 0.1756,
            "tier": "TIER_1_AUTO_FIX",
            "hard_gates_passed": True,
            "reasons": ["Risk score 0.1756 is below Tier 1 ceiling 0.30; safe for autonomous inline patch"],
        }
    elif tier == "TIER_2_ASSIST":
        return {
            "failure_class": "nullability",
            "model_name": "stg_customers",
            "patched_sql": "SELECT id AS customer_id, COALESCE(email, '') AS email FROM raw.raw_customers",
            "c_ast": 1.0,
            "s_name": 1.0,
            "t_compat": 1.0,
            "i_catalog": 1.0,
            "ast_rule_valid": True,
            "f_tests": 0.0,
            "tests_passed": 4,
            "tests_total": 4,
            "d_impact": 0.2891,
            "u_ast": 0.0,
            "t_risk": 0.0,
            "risk_score": 0.1156,
            "tier": "TIER_2_ASSIST",
            "hard_gates_passed": True,
            "reasons": ["Mandatory Tier 2 Assist override triggered by high-impact drift class 'nullability'"],
        }
    else:
        return {
            "failure_class": "grain_violation",
            "model_name": "stg_orders",
            "patched_sql": "SELECT order_id, customer_id FROM raw.raw_orders",
            "c_ast": 0.0,
            "s_name": 0.0,
            "t_compat": 0.0,
            "i_catalog": 0.0,
            "ast_rule_valid": False,
            "f_tests": 0.50,
            "tests_passed": 2,
            "tests_total": 4,
            "d_impact": 0.4582,
            "risk_score": 1.0,
            "tier": "TIER_3_FALLBACK",
            "hard_gates_passed": False,
            "reasons": [
                "Hard Gate 1 Violation: F_tests=0.5000 > 0.0",
                "Deterministic AST repair cannot resolve failure class 'grain_violation'",
            ],
        }


# ==============================================================================
# 1. Audit Markdown Builder Tests
# ==============================================================================

def test_build_audit_markdown_includes_metrics_and_diff():
    """Verify audit Markdown report contains C_AST, F_tests, Risk Score, reasons, and diff."""
    pipeline_res = _sample_pipeline_result("TIER_2_ASSIST")
    patch = _sample_patch()

    md = build_audit_markdown(pipeline_res, git_patch=patch)

    assert "TIER_2_ASSIST" in md
    assert "nullability" in md
    assert "stg_customers" in md
    assert "C_AST" in md
    assert "S_name=1.00" in md
    assert "T_compat=1.00" in md
    assert "I_catalog=1.00" in md
    assert "F_tests" in md
    assert "4 / 4" in md
    assert "Risk Score" in md
    assert "0.12" in md
    assert "0.4*D_impact + 0.4*U_ast + 0.2*T_risk" in md
    assert "D_impact=0.29" in md
    assert "U_ast=0.00" in md
    assert "T_risk=0.00" in md
    assert "Mandatory Tier 2 Assist override" in md
    assert "```diff" in md
    assert "+    contact_number AS customer_phone," in md
    assert "```" in md


# ==============================================================================
# 2. Dry-Run Tier Routing Tests
# ==============================================================================

def test_execute_remediation_dry_run_tier_1_auto_merge():
    """Verify TIER_1_AUTO_FIX routes to PR_AUTO_MERGED in dry_run=True mode."""
    res = execute_github_remediation(
        pipeline_result=_sample_pipeline_result("TIER_1_AUTO_FIX"),
        git_patch=_sample_patch(),
        dry_run=True,
        repo="acme/driftops",
    )

    assert isinstance(res, RemediationActionResult)
    assert res.action_type == "PR_AUTO_MERGED"
    assert res.tier == "TIER_1_AUTO_FIX"
    assert res.auto_merged is True
    assert "driftops-auto-fix" in res.labels
    assert res.html_url == "https://github.com/acme/driftops/pull/101"
    assert res.branch_name == "driftops/fix-stg_customers-column_rename-a1b2c3d4"
    assert res.dry_run is True


def test_execute_remediation_dry_run_tier_2_assist():
    """Verify TIER_2_ASSIST routes to PR_ASSIST_OPENED in dry_run=True mode."""
    res = execute_github_remediation(
        pipeline_result=_sample_pipeline_result("TIER_2_ASSIST"),
        git_patch=_sample_patch("driftops/fix-stg_customers-nullability-11223344"),
        dry_run=True,
        repo="acme/driftops",
    )

    assert res.action_type == "PR_ASSIST_OPENED"
    assert res.tier == "TIER_2_ASSIST"
    assert res.auto_merged is False
    assert "driftops-assist-review" in res.labels
    assert res.html_url == "https://github.com/acme/driftops/pull/101"
    assert res.dry_run is True


def test_execute_remediation_dry_run_tier_3_escalation():
    """Verify TIER_3_FALLBACK routes to ISSUE_ESCALATED in dry_run=True mode."""
    res = execute_github_remediation(
        pipeline_result=_sample_pipeline_result("TIER_3_FALLBACK"),
        git_patch=None,
        dry_run=True,
        repo="acme/driftops",
    )

    assert res.action_type == "ISSUE_ESCALATED"
    assert res.tier == "TIER_3_FALLBACK"
    assert res.auto_merged is False
    assert "driftops-escalation" in res.labels
    assert res.html_url == "https://github.com/acme/driftops/issues/102"
    assert res.branch_name is None
    assert res.dry_run is True


def test_execute_remediation_missing_token_falls_back_to_dry_run():
    """Verify dry_run=False without a real token safely simulates offline."""
    with patch("src.remediation.github_client.httpx.post") as mock_post:
        res = execute_github_remediation(
            pipeline_result=_sample_pipeline_result("TIER_1_AUTO_FIX"),
            git_patch=_sample_patch(),
            dry_run=False,
            github_token=None,
            repo="acme/driftops",
        )
        mock_post.assert_not_called()
        assert res.dry_run is True
        assert res.action_type == "PR_AUTO_MERGED"


# ==============================================================================
# 3. Mocked Live GitHub REST API Dispatch Tests
# ==============================================================================

def test_execute_remediation_live_tier_1_calls_pulls_api():
    """Verify dry_run=False with token posts PR payload to GitHub /pulls endpoint."""
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"html_url": "https://github.com/acme/driftops/pull/42"}
    mock_resp.raise_for_status.return_value = None

    patch_info = _sample_patch()

    with patch("src.remediation.github_client.httpx.post", return_value=mock_resp) as mock_post:
        res = execute_github_remediation(
            pipeline_result=_sample_pipeline_result("TIER_1_AUTO_FIX"),
            git_patch=patch_info,
            dry_run=False,
            github_token="ghp_test_live_token_123",
            repo="acme/driftops",
        )

    mock_post.assert_called_once()
    call_url = mock_post.call_args.args[0]
    call_kwargs = mock_post.call_args.kwargs

    assert call_url == "https://api.github.com/repos/acme/driftops/pulls"
    assert call_kwargs["headers"]["Authorization"] == "Bearer ghp_test_live_token_123"
    assert call_kwargs["json"]["head"] == patch_info.branch_name
    assert call_kwargs["json"]["base"] == "main"
    assert call_kwargs["json"]["labels"] == ["driftops-auto-fix"]
    assert call_kwargs["json"]["auto_merged"] is True

    assert res.dry_run is False
    assert res.action_type == "PR_AUTO_MERGED"
    assert res.html_url == "https://github.com/acme/driftops/pull/42"


def test_execute_remediation_live_tier_3_calls_issues_api():
    """Verify dry_run=False for TIER_3_FALLBACK posts Issue payload to /issues endpoint."""
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"html_url": "https://github.com/acme/driftops/issues/88"}
    mock_resp.raise_for_status.return_value = None

    with patch("src.remediation.github_client.httpx.post", return_value=mock_resp) as mock_post:
        res = execute_github_remediation(
            pipeline_result=_sample_pipeline_result("TIER_3_FALLBACK"),
            git_patch=None,
            dry_run=False,
            github_token="ghp_test_live_token_123",
            repo="acme/driftops",
        )

    mock_post.assert_called_once()
    call_url = mock_post.call_args.args[0]
    call_kwargs = mock_post.call_args.kwargs

    assert call_url == "https://api.github.com/repos/acme/driftops/issues"
    assert call_kwargs["headers"]["Authorization"] == "Bearer ghp_test_live_token_123"
    assert call_kwargs["json"]["labels"] == ["driftops-escalation"]
    assert "grain_violation" in call_kwargs["json"]["body"]

    assert res.dry_run is False
    assert res.action_type == "ISSUE_ESCALATED"
    assert res.html_url == "https://github.com/acme/driftops/issues/88"
