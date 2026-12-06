"""End-to-End Remediation Integration Test Suite for DriftOps (Phase 3).

Verifies full pipeline orchestration wired with Git patch synthesis and GitHub PR /
Escalation Issue remediation dispatch across all 3 Execution Tiers:
1. Tier 1 Auto-Fix (Class 1 Column Rename) -> Git branch diff + PR_AUTO_MERGED
2. Tier 2 Assist (Class 4 Nullability Shift) -> Git branch diff + PR_ASSIST_OPENED
3. Tier 3 Fallback (Class 6 Semantic Shift) -> No Git branch (git_patch is None) + ISSUE_ESCALATED
4. CLI runlog [9] REMEDIATION ACTION row formatting & opt-out flag (`enable_remediation=False`).

Project ID: F26-176-DriftOps
Module: tests/test_remediation_e2e.py
"""

from main import format_runlog
from src.orchestrator.runner import run_drift_repair_pipeline


def test_remediation_e2e_tier_1_auto_fix():
    """Verify Class 1 column rename routes to TIER_1_AUTO_FIX with Git patch & PR_AUTO_MERGED."""
    broken_sql = (
        "SELECT\n"
        "    id AS customer_id,\n"
        "    customer_phone,\n"
        "    email\n"
        "FROM raw.raw_customers"
    )
    mock_sandbox = {"f_tests": 0.0, "total": 4, "passed": 4, "failed": 0}

    result = run_drift_repair_pipeline(
        broken_sql=broken_sql,
        old_column="customer_phone",
        # High-confidence rename (C_AST ~0.97) so R ~0.17 stays in Tier 1
        new_column="customer_phone_number",
        model_name="stg_customers",
        n_downstream=1,
        failure_class="column_rename",
        mock_sandbox_result=mock_sandbox,
        enable_remediation=True,
        remediate_dry_run=True,
    )

    assert result["tier"] == "TIER_1_AUTO_FIX"
    assert result["hard_gates_passed"] is True

    git_patch = result["git_patch"]
    assert git_patch is not None
    assert git_patch["branch_name"].startswith("driftops/fix-")
    assert git_patch["dry_run"] is True
    assert git_patch["committed"] is False
    assert "-    customer_phone," in git_patch["unified_diff"]
    assert "customer_phone_number AS customer_phone" in git_patch["unified_diff"]
    assert "\n+" in git_patch["unified_diff"]

    remediation = result["remediation"]
    assert remediation is not None
    assert remediation["action_type"] == "PR_AUTO_MERGED"
    assert remediation["tier"] == "TIER_1_AUTO_FIX"
    assert remediation["auto_merged"] is True
    assert remediation["branch_name"] == git_patch["branch_name"]
    assert remediation["dry_run"] is True
    assert "pull/101" in remediation["html_url"]


def test_remediation_e2e_tier_2_assist():
    """Verify Class 4 nullability shift routes to TIER_2_ASSIST with Git patch & PR_ASSIST_OPENED."""
    broken_sql = "SELECT id AS customer_id, email FROM raw.raw_customers"
    mock_sandbox = {"f_tests": 0.0, "total": 4, "passed": 4, "failed": 0}

    result = run_drift_repair_pipeline(
        broken_sql=broken_sql,
        model_name="stg_customers",
        n_downstream=1,
        failure_class="nullability",
        payload={"column_name": "email", "default_value": "''"},
        mock_sandbox_result=mock_sandbox,
        enable_remediation=True,
        remediate_dry_run=True,
    )

    assert result["tier"] == "TIER_2_ASSIST"
    assert result["hard_gates_passed"] is True

    git_patch = result["git_patch"]
    assert git_patch is not None
    assert git_patch["branch_name"].startswith("driftops/fix-")
    assert git_patch["dry_run"] is True
    assert "COALESCE(email, '')" in git_patch["unified_diff"]

    remediation = result["remediation"]
    assert remediation is not None
    assert remediation["action_type"] == "PR_ASSIST_OPENED"
    assert remediation["tier"] == "TIER_2_ASSIST"
    assert remediation["auto_merged"] is False
    assert remediation["branch_name"] == git_patch["branch_name"]
    assert remediation["dry_run"] is True


def test_remediation_e2e_nullability_without_default_opens_assist_issue():
    """Verify nullability drift with no engineer default creates no branch and opens an assist Issue."""
    broken_sql = "SELECT id AS customer_id, email FROM raw.raw_customers"

    result = run_drift_repair_pipeline(
        broken_sql=broken_sql,
        model_name="stg_customers",
        n_downstream=1,
        failure_class="nullability",
        payload={"column_name": "email"},
        enable_remediation=True,
        remediate_dry_run=True,
    )

    assert result["tier"] == "TIER_2_ASSIST"
    assert result["patched_sql"] == broken_sql
    assert result["git_patch"] is None
    assert result["tests_total"] == 0
    remediation = result["remediation"]
    assert remediation["action_type"] == "ISSUE_ASSIST_REQUESTED"
    assert "issues" in remediation["html_url"]


def test_remediation_e2e_tier_3_fallback_escalation():
    """Verify Class 6 semantic shift skips Git branching (None) and emits ISSUE_ESCALATED."""
    broken_sql = "SELECT id AS customer_id, email FROM raw.raw_customers WHERE status = 'ACTIVE'"
    mock_sandbox = {"f_tests": 0.0, "total": 4, "passed": 4, "failed": 0}

    result = run_drift_repair_pipeline(
        broken_sql=broken_sql,
        model_name="stg_customers",
        n_downstream=1,
        failure_class="semantic_shift",
        mock_sandbox_result=mock_sandbox,
        enable_remediation=True,
        remediate_dry_run=True,
    )

    assert result["tier"] == "TIER_3_FALLBACK"
    assert result["hard_gates_passed"] is False
    assert result["git_patch"] is None

    remediation = result["remediation"]
    assert remediation is not None
    assert remediation["action_type"] == "ISSUE_ESCALATED"
    assert remediation["tier"] == "TIER_3_FALLBACK"
    assert remediation["branch_name"] is None
    assert "issues/102" in remediation["html_url"]
    assert "semantic_shift" in remediation["body_markdown"]


def test_remediation_e2e_cli_runlog_and_disable_flag():
    """Verify CLI runlog displays [9] REMEDIATION ACTION and enable_remediation=False skips dispatch."""
    broken_sql = "SELECT id, customer_phone FROM raw.raw_customers"
    mock_sandbox = {"f_tests": 0.0, "total": 4, "passed": 4, "failed": 0}

    enabled_res = run_drift_repair_pipeline(
        broken_sql=broken_sql,
        old_column="customer_phone",
        new_column="customer_phone_number",
        mock_sandbox_result=mock_sandbox,
        enable_remediation=True,
        remediate_dry_run=True,
    )
    runlog = format_runlog(enabled_res)
    assert "[9] REMEDIATION ACTION" in runlog
    assert "PR_AUTO_MERGED" in runlog
    assert "(Dry-Run)" in runlog

    disabled_res = run_drift_repair_pipeline(
        broken_sql=broken_sql,
        old_column="customer_phone",
        new_column="contact_number",
        mock_sandbox_result=mock_sandbox,
        enable_remediation=False,
    )
    assert "git_patch" not in disabled_res
    assert "remediation" not in disabled_res
