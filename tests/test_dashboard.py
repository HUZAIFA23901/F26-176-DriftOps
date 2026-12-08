"""Smoke & integration unit tests for the DriftOps Multi-Tab Streamlit Dashboard.

Verifies:
1. All 7 taxonomy failure classes (8 presets) execute cleanly through Tab 1 helpers.
2. Blast radius scaling adjusts D_impact, Risk Score, and Decision Tier.
3. Proactive Pre-flight presets execute cleanly through Tab 2 helpers.
4. Reactive Webhook log presets dispatch via FastAPI TestClient in Tab 3 helpers.
5. Session Audit Log entry formatting & full Streamlit AppTest rendering with 0 exceptions.

Project ID: F26-176-DriftOps
Module: tests/test_dashboard.py
"""

from pathlib import Path

import dashboard.app as dashboard_app
from dashboard.app import (
    SCENARIOS,
    build_hard_gates_table,
    create_audit_entry,
    execute_dashboard_pipeline,
    execute_preflight_scan,
    execute_webhook_simulation,
    format_tier_banner,
    get_preflight_preset_names,
    get_scenario_config,
    get_scenario_names,
    get_webhook_preset_names,
)


def test_dashboard_imports_and_scenario_coverage():
    """Verify dashboard module imports cleanly and covers all 7 taxonomy classes."""
    assert hasattr(dashboard_app, "render_dashboard")
    names = get_scenario_names()
    assert len(names) == 8

    failure_classes = {SCENARIOS[n]["failure_class"] for n in names}
    expected_classes = {
        "column_rename",
        "type_shift",
        "column_drop_add",
        "nullability",
        "model_rename",
        "semantic_shift",
        "grain_violation",
    }
    assert expected_classes.issubset(failure_classes)


def test_execute_dashboard_pipeline_across_all_scenarios():
    """Verify every Tab 1 scenario executes cleanly with expected tier & GitOps action."""
    expected_tiers = {
        # Weak lexical match near the C_AST floor (U_ast ~0.82) -> R ~0.44
        "Class 1: Column Rename (customer_phone -> contact_number)": ("TIER_2_ASSIST", "PR_ASSIST_OPENED"),
        "Class 2A: Type Shift — Upstream BIGINT -> INTEGER (lossless restore)": ("TIER_1_AUTO_FIX", "PR_AUTO_MERGED"),
        "Class 2B: Type Shift — Upstream VARCHAR -> INTEGER (restore needs review)": ("TIER_2_ASSIST", "PR_ASSIST_OPENED"),
        "Class 3: Dropped Column (legacy_fax_number)": ("TIER_2_ASSIST", "PR_ASSIST_OPENED"),
        "Class 4: Nullability Loosened (email: NOT NULL -> NULLABLE)": ("TIER_2_ASSIST", "ISSUE_ASSIST_REQUESTED"),
        "Class 5: Model/Table Identifier Rename (raw.raw_customers -> raw.customers_v2)": ("TIER_1_AUTO_FIX", "PR_AUTO_MERGED"),
        "Class 6: Semantic / Business Logic Shift (WHERE filter altered)": ("TIER_3_FALLBACK", "ISSUE_ESCALATED"),
        "Class 7: Grain & PK Uniqueness Violation (F_tests > 0)": ("TIER_3_FALLBACK", "ISSUE_ESCALATED"),
    }

    for name, (exp_tier, exp_action) in expected_tiers.items():
        res = execute_dashboard_pipeline(
            scenario_name=name,
            n_downstream=1,
            use_mock_sandbox=True,
        )
        assert res["tier"] == exp_tier, f"Unexpected tier for {name}"
        assert res["remediation"]["action_type"] == exp_action, f"Unexpected action for {name}"


def test_dashboard_blast_radius_escalates_tier_and_risk():
    """Verify increasing n_downstream elevates D_impact, Risk Score, and Execution Tier."""
    scenario = "Class 1: Column Rename (customer_phone -> contact_number)"
    low_blast = execute_dashboard_pipeline(scenario, n_downstream=1, use_mock_sandbox=True)
    high_blast = execute_dashboard_pipeline(scenario, n_downstream=10, use_mock_sandbox=True)

    # D_impact = min(1, log2(1 + N) / log2(11))
    assert low_blast["d_impact"] == 0.2891
    assert high_blast["d_impact"] == 1.00
    assert high_blast["risk_score"] > low_blast["risk_score"]
    assert low_blast["tier"] == "TIER_2_ASSIST"
    assert high_blast["tier"] == "TIER_3_FALLBACK"

    # A lossless Class 2 restore escalates from Tier 1 to Tier 2 as the blast radius grows
    lossless = "Class 2A: Type Shift — Upstream BIGINT -> INTEGER (lossless restore)"
    assert execute_dashboard_pipeline(lossless, n_downstream=1, use_mock_sandbox=True)["tier"] == "TIER_1_AUTO_FIX"
    assert execute_dashboard_pipeline(lossless, n_downstream=10, use_mock_sandbox=True)["tier"] == "TIER_2_ASSIST"


def test_preflight_tab_helper_multi_drift_scan():
    """Verify Tab 2 execute_preflight_scan detects compound drift and routes tiers properly."""
    presets = get_preflight_preset_names()
    assert len(presets) >= 2

    scan = execute_preflight_scan(presets[0], n_downstream=1, use_mock_sandbox=True)
    assert len(scan["baseline_rows"]) > 0
    assert len(scan["live_rows"]) > 0
    reports = scan["reports"]
    assert len(reports) == 2

    tiers_by_class = {r["failure_class"]: r["tier"] for r in reports}
    assert tiers_by_class["column_rename"] == "TIER_1_AUTO_FIX"
    assert tiers_by_class["nullability"] == "TIER_2_ASSIST"


def test_webhook_tab_helper_simulation():
    """Verify Tab 3 execute_webhook_simulation dispatches via FastAPI TestClient."""
    presets = get_webhook_preset_names()
    assert len(presets) >= 3

    resp = execute_webhook_simulation(
        error_message=(
            'column "customer_phone" does not exist\n'
            'HINT:  Perhaps you meant to reference the column "contact_number".'
        ),
        model_name="stg_customers",
        failed_sql="SELECT id, customer_phone FROM raw.raw_customers",
        downstream_count=1,
        use_mock_sandbox=True,
    )
    assert resp["status"] == "processed"
    assert resp["detected_class"] == "column_rename"
    assert resp["decision_summary"]["tier"] == "TIER_2_ASSIST"
    assert resp["decision_summary"]["remediation"]["action_type"] == "PR_ASSIST_OPENED"


def test_hard_gates_table_banner_and_audit_entry():
    """Verify hard gate table, tier banners, and session audit log helper."""
    res_pass = execute_dashboard_pipeline(
        "Class 1: Column Rename (customer_phone -> contact_number)",
        use_mock_sandbox=True,
    )
    rows_pass = build_hard_gates_table(res_pass)
    assert len(rows_pass) == 3
    assert all(r["Gate Status"] == "PASS" for r in rows_pass)

    res_fail = execute_dashboard_pipeline(
        "Class 7: Grain & PK Uniqueness Violation (F_tests > 0)",
        use_mock_sandbox=True,
    )
    rows_fail = build_hard_gates_table(res_fail)
    assert any(r["Gate Status"] == "FAIL" for r in rows_fail)

    assert format_tier_banner("TIER_1_AUTO_FIX", "column_rename")[0] == "success"
    assert format_tier_banner("TIER_2_ASSIST", "nullability")[0] == "warning"
    assert format_tier_banner("TIER_3_FALLBACK", "grain_violation")[0] == "error"

    assert get_scenario_config("unknown_key")["failure_class"] == "column_rename"

    entry = create_audit_entry(
        source_mode="Studio (Single-Drift)",
        model_name="stg_customers",
        failure_class="column_rename",
        c_ast=0.84,
        risk_score=0.18,
        tier="TIER_1_AUTO_FIX",
        action_type="PR_AUTO_MERGED",
    )
    assert entry["Model"] == "stg_customers"
    assert entry["Tier"] == "TIER_1_AUTO_FIX"
    assert entry["GitOps Action"] == "PR_AUTO_MERGED"


def test_streamlit_multi_tab_app_renders_cleanly():
    """Verify multi-tab dashboard/app.py renders without exceptions in Streamlit AppTest."""
    from streamlit.testing.v1 import AppTest

    app_path = Path(__file__).resolve().parent.parent / "dashboard" / "app.py"
    at = AppTest.from_file(str(app_path), default_timeout=15)
    at.run()

    assert len(at.exception) == 0
    assert any("DriftOps" in t.value for t in at.title)
    assert [t.label for t in at.tabs] == ["Repair", "Pre-flight scan", "Webhook", "History"]
    # One result is shown on first load: three key numbers, details collapsed.
    assert [m.label for m in at.metric] == ["Confidence (C_AST)", "Risk (R)", "Sandbox tests"]
    assert all(not e.proto.expanded for e in at.expander)
    # The first-load run is recorded in the History tab.
    assert len(at.session_state["audit_history"]) == 1
    # Default scenario (Class 1, customer_phone -> contact_number, N=1) is Tier 2 -> warning banner
    assert len(at.success) == 0
    assert len(at.warning) == 1


def test_streamlit_preflight_and_webhook_interactions_render():
    """Scan and webhook buttons render their results without exceptions and log to History."""
    from streamlit.testing.v1 import AppTest

    app_path = Path(__file__).resolve().parent.parent / "dashboard" / "app.py"
    at = AppTest.from_file(str(app_path), default_timeout=30)
    at.run()

    at.button(key="tab2_scan_button").click().run()
    assert len(at.exception) == 0
    assert any("drift(s) found" in s.value for s in at.subheader)
    after_scan = len(at.session_state["audit_history"])
    assert after_scan > 1

    next(b for b in at.button if b.label == "Send webhook").click().run()
    assert len(at.exception) == 0
    assert len(at.session_state["audit_history"]) == after_scan + 1
    assert any("Detected drift class" in c.value for c in at.caption)
