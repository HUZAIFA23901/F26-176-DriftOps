"""Interactive Multi-Tab Dual-Mode Streamlit Dashboard for DriftOps.

Provides a 3-tab executive workspace:
- Tab 1: Single-Drift Repair & Gate Studio (all 7 failure classes + live SQL editor)
- Tab 2: Proactive Pre-flight Monitor (baseline vs live schema diffs & multi-drift scan)
- Tab 3: Reactive Webhook Simulator (live FastAPI TestClient webhook log ingestion)
Plus a real-time Session Audit Log tracking every evaluated drift repair.

Launch via CLI:
    python main.py --dashboard
or directly:
    streamlit run dashboard/app.py

Project ID: F26-176-DriftOps
Module: dashboard/app.py
"""

from datetime import datetime
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Tuple

# Ensure project root is importable when invoked via `streamlit run dashboard/app.py`
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.config import get_settings
from src.detector.preflight import ColumnSchema, TableSchema
from src.gate.risk_calculator import explain_risk_breakdown
from src.orchestrator.runner import run_drift_repair_pipeline, run_preflight_pipeline


# ==============================================================================
# Pre-Loaded 7-Class Schema Drift Scenario Registry (Tab 1)
# ==============================================================================

SCENARIOS: Dict[str, Dict[str, Any]] = {
    "Class 1: Column Rename (customer_phone -> contact_number)": {
        "class_id": "Class 1",
        "failure_class": "column_rename",
        "model_name": "stg_customers",
        "old_column": "customer_phone",
        "new_column": "contact_number",
        "source_type": "VARCHAR",
        "target_type": "VARCHAR",
        "broken_sql": (
            "SELECT\n"
            "    id AS customer_id,\n"
            "    customer_phone,\n"
            "    email,\n"
            "    created_at\n"
            "FROM raw.raw_customers"
        ),
        "payload": {
            "old_col": "customer_phone",
            "new_col": "contact_number",
        },
        "mock_sandbox_result": {
            "f_tests": 0.0,
            "total": 4,
            "passed": 4,
            "failed": 0,
            "port": 5433,
            "logs": ["PASS: 4 of 4 dbt assertions succeeded in shadow PostgreSQL 15."],
        },
        "description": "Upstream column 'customer_phone' renamed to 'contact_number'. Rewritten via AST aliasing.",
    },
    "Class 2A: Type Shift — Upstream BIGINT -> INTEGER (lossless restore)": {
        "class_id": "Class 2A",
        "failure_class": "type_shift",
        "model_name": "stg_orders",
        "old_column": None,
        "new_column": None,
        "source_type": "BIGINT",
        "target_type": "INTEGER",
        "broken_sql": (
            "SELECT\n"
            "    order_id,\n"
            "    customer_id,\n"
            "    amount_cents\n"
            "FROM raw.raw_orders"
        ),
        "payload": {
            "column_name": "amount_cents",
            "baseline_type": "BIGINT",
            "live_type": "INTEGER",
        },
        "mock_sandbox_result": {
            "f_tests": 0.0,
            "total": 4,
            "passed": 4,
            "failed": 0,
            "port": 5433,
            "logs": ["PASS: Lossless INTEGER -> BIGINT cast restores the BIGINT contract across 4 dbt tests."],
        },
        "description": "Upstream amount_cents changed from BIGINT to INTEGER. Casting back to the BIGINT contract is lossless, so Tier 1 is allowed.",
    },
    "Class 2B: Type Shift — Upstream VARCHAR -> INTEGER (restore needs review)": {
        "class_id": "Class 2B",
        "failure_class": "type_shift",
        "model_name": "stg_customers",
        "old_column": None,
        "new_column": None,
        "source_type": "VARCHAR",
        "target_type": "INTEGER",
        "broken_sql": (
            "SELECT\n"
            "    id AS customer_id,\n"
            "    loyalty_tier,\n"
            "    email\n"
            "FROM raw.raw_customers"
        ),
        "payload": {
            "column_name": "loyalty_tier",
            "baseline_type": "VARCHAR",
            "live_type": "INTEGER",
        },
        "mock_sandbox_result": {
            "f_tests": 0.0,
            "total": 4,
            "passed": 4,
            "failed": 0,
            "port": 5433,
            "logs": ["PASS: CAST(loyalty_tier AS VARCHAR) restores the VARCHAR contract; flagged for human review (Tier 2)."],
        },
        "description": "Upstream loyalty_tier changed from VARCHAR to INTEGER. The patch casts it back to VARCHAR; this cast is not on the lossless list, so Tier 2 Assist review is required.",
    },
    "Class 3: Dropped Column (legacy_fax_number)": {
        "class_id": "Class 3",
        "failure_class": "column_drop_add",
        "model_name": "stg_customers",
        "old_column": None,
        "new_column": None,
        "source_type": "VARCHAR",
        "target_type": "VARCHAR",
        "broken_sql": (
            "SELECT\n"
            "    id AS customer_id,\n"
            "    legacy_fax_number,\n"
            "    email\n"
            "FROM raw.raw_customers"
        ),
        "payload": {
            "dropped_columns": ["legacy_fax_number"],
            "added_columns": [],
        },
        "mock_sandbox_result": {
            "f_tests": 0.0,
            "total": 4,
            "passed": 4,
            "failed": 0,
            "port": 5433,
            "logs": ["PASS: NULL AS legacy_fax_number placeholder preserves downstream schema contract."],
        },
        "description": "Column 'legacy_fax_number' dropped upstream. Replaced with safe NULL placeholder for Tier 2 review.",
    },
    "Class 4: Nullability Loosened (email: NOT NULL -> NULLABLE)": {
        "class_id": "Class 4",
        "failure_class": "nullability",
        "model_name": "stg_customers",
        "old_column": None,
        "new_column": None,
        "source_type": "VARCHAR",
        "target_type": "VARCHAR",
        "broken_sql": (
            "SELECT\n"
            "    id AS customer_id,\n"
            "    email,\n"
            "    created_at\n"
            "FROM raw.raw_customers"
        ),
        "payload": {
            "column_name": "email",
        },
        "mock_sandbox_result": {
            "f_tests": 0.0,
            "total": 4,
            "passed": 4,
            "failed": 0,
            "port": 5433,
            "logs": ["Sandbox skipped: no automated patch is synthesized for nullability drift."],
        },
        "description": "Upstream 'email' can now be NULL. DriftOps does not invent a default (that would make not_null tests pass by construction); it opens a Tier 2 Assist issue for an engineer to decide.",
    },
    "Class 5: Model/Table Identifier Rename (raw.raw_customers -> raw.customers_v2)": {
        "class_id": "Class 5",
        "failure_class": "model_rename",
        "model_name": "stg_customers",
        "old_column": None,
        "new_column": None,
        "source_type": "VARCHAR",
        "target_type": "VARCHAR",
        "broken_sql": (
            "SELECT\n"
            "    id AS customer_id,\n"
            "    email,\n"
            "    status\n"
            "FROM raw.raw_customers"
        ),
        "payload": {
            "old_model_name": "raw.raw_customers",
            "new_model_name": "raw.customers_v2",
            "old_table_name": "raw_customers",
            "new_table_name": "customers_v2",
        },
        "mock_sandbox_result": {
            "f_tests": 0.0,
            "total": 4,
            "passed": 4,
            "failed": 0,
            "port": 5433,
            "logs": ["PASS: Upstream relation reference updated cleanly to raw.customers_v2."],
        },
        "description": "Upstream source table renamed from raw.raw_customers to raw.customers_v2. AST rewrites FROM target.",
    },
    "Class 6: Semantic / Business Logic Shift (WHERE filter altered)": {
        "class_id": "Class 6",
        "failure_class": "semantic_shift",
        "model_name": "stg_customers",
        "old_column": None,
        "new_column": None,
        "source_type": "VARCHAR",
        "target_type": "VARCHAR",
        "broken_sql": (
            "SELECT\n"
            "    id AS customer_id,\n"
            "    email,\n"
            "    status\n"
            "FROM raw.raw_customers\n"
            "WHERE status = 'ACTIVE'"
        ),
        "payload": {
            "reason": "Upstream filter semantics altered (ACTIVE vs VERIFIED)",
        },
        "mock_sandbox_result": {
            "f_tests": 0.0,
            "total": 4,
            "passed": 4,
            "failed": 0,
            "port": 5433,
            "logs": ["BLOCKED: Automated repair halted; business filter alterations forbidden by policy."],
        },
        "description": "Semantic filter change detected. DriftOps strictly blocks AST guesswork and escalates via Tier 3.",
    },
    "Class 7: Grain & PK Uniqueness Violation (F_tests > 0)": {
        "class_id": "Class 7",
        "failure_class": "grain_violation",
        "model_name": "stg_orders",
        "old_column": None,
        "new_column": None,
        "source_type": "INTEGER",
        "target_type": "INTEGER",
        "broken_sql": (
            "SELECT\n"
            "    order_id,\n"
            "    customer_id,\n"
            "    order_total\n"
            "FROM raw.raw_orders"
        ),
        "payload": {
            "reason": "duplicate key value violates unique constraint 'orders_pkey' (Got 2 results, fail if != 0)",
        },
        "mock_sandbox_result": {
            "f_tests": 0.50,
            "total": 4,
            "passed": 2,
            "failed": 2,
            "port": 5433,
            "logs": [
                "FAIL: unique_stg_orders_order_id (Got 2 duplicate rows, configured to fail if != 0)",
                "Hard Gate 1 Violation triggered.",
            ],
        },
        "description": "Upstream duplicate rows broke primary key uniqueness assertions. Blocked immediately via Tier 3 Fallback.",
    },
}


# ==============================================================================
# Pre-Loaded Proactive Pre-Flight Manifest Presets (Tab 2)
# ==============================================================================

PREFLIGHT_PRESETS: Dict[str, Dict[str, Any]] = {
    "Multi-Drift: Column Rename + Nullability Shift (raw.raw_customers)": {
        "description": "Simultaneous Class 1 column rename (customer_phone -> cust_phone) and Class 4 nullability loosening on email (NOT NULL -> NULLABLE).",
        "baseline": {
            "raw.raw_customers": TableSchema(
                table_name="raw.raw_customers",
                columns={
                    "id": ColumnSchema("id", "integer", is_nullable=False),
                    "customer_phone": ColumnSchema("customer_phone", "varchar", is_nullable=True),
                    "email": ColumnSchema("email", "varchar", is_nullable=False),
                },
            )
        },
        "live": {
            "raw.raw_customers": TableSchema(
                table_name="raw.raw_customers",
                columns={
                    "id": ColumnSchema("id", "integer", is_nullable=False),
                    "cust_phone": ColumnSchema("cust_phone", "varchar", is_nullable=True),
                    "email": ColumnSchema("email", "varchar", is_nullable=True),
                },
            )
        },
        "model_sql_map": {
            "stg_customers": "SELECT id, customer_phone, email FROM raw.raw_customers"
        },
    },
    "Compound Schema Mutation: Dropped Column + Type Widening (raw.raw_orders)": {
        "description": "Class 3 dropped column (legacy_notes) alongside Class 2 lossless integer widening (amount: integer -> bigint).",
        "baseline": {
            "raw.raw_orders": TableSchema(
                table_name="raw.raw_orders",
                columns={
                    "order_id": ColumnSchema("order_id", "integer", is_nullable=False),
                    "legacy_notes": ColumnSchema("legacy_notes", "varchar", is_nullable=True),
                    "amount": ColumnSchema("amount", "integer", is_nullable=False),
                },
            )
        },
        "live": {
            "raw.raw_orders": TableSchema(
                table_name="raw.raw_orders",
                columns={
                    "order_id": ColumnSchema("order_id", "integer", is_nullable=False),
                    "amount": ColumnSchema("amount", "bigint", is_nullable=False),
                },
            )
        },
        "model_sql_map": {
            "stg_orders": "SELECT order_id, legacy_notes, amount FROM raw.raw_orders"
        },
    },
    "Upstream Relation Migration: Table Rename (raw.customers_v1 -> raw.customers_v2)": {
        "description": "Class 5 upstream warehouse table rename detected via >= 80% column signature overlap.",
        "baseline": {
            "raw.customers_v1": TableSchema(
                table_name="raw.customers_v1",
                columns={
                    "id": ColumnSchema("id", "integer", is_nullable=False),
                    "email": ColumnSchema("email", "varchar", is_nullable=True),
                    "status": ColumnSchema("status", "varchar", is_nullable=True),
                },
            )
        },
        "live": {
            "raw.customers_v2": TableSchema(
                table_name="raw.customers_v2",
                columns={
                    "id": ColumnSchema("id", "integer", is_nullable=False),
                    "email": ColumnSchema("email", "varchar", is_nullable=True),
                    "status": ColumnSchema("status", "varchar", is_nullable=True),
                },
            )
        },
        "model_sql_map": {
            "stg_customers": "SELECT id, email, status FROM raw.customers_v1"
        },
    },
}


# ==============================================================================
# Pre-Loaded Reactive Webhook Failure Log Presets (Tab 3)
# ==============================================================================

WEBHOOK_PRESETS: Dict[str, Dict[str, Any]] = {
    "Class 1: PostgreSQL Missing Column + Rename HINT": {
        "model_name": "stg_customers",
        "failed_sql": "SELECT id, customer_phone, email FROM raw.raw_customers",
        "error_message": (
            'column "customer_phone" does not exist\n'
            'HINT:  Perhaps you meant to reference the column "contact_number".'
        ),
    },
    "Class 3: PostgreSQL Missing Column (No Hint -> Column Drop)": {
        "model_name": "stg_customers",
        "failed_sql": "SELECT id, legacy_fax_number, email FROM raw.raw_customers",
        "error_message": 'ERROR: column "legacy_fax_number" does not exist in relation "raw.raw_customers"',
    },
    "Class 4: PostgreSQL NOT NULL Constraint Violation": {
        "model_name": "stg_customers",
        "failed_sql": "SELECT id, email FROM raw.raw_customers",
        "error_message": 'ERROR: null value in column "email" of relation "stg_customers" violates not-null constraint',
    },
    "Class 7: Unique Constraint / dbt Grain Violation": {
        "model_name": "stg_orders",
        "failed_sql": "SELECT order_id, customer_id FROM raw.raw_orders",
        "error_message": 'ERROR: duplicate key value violates unique constraint "orders_pkey"',
    },
}


# ==============================================================================
# Modular Business Logic Helpers (Test-Safe / Streamlit-Independent)
# ==============================================================================

def get_scenario_names() -> List[str]:
    """Return ordered list of all pre-configured DriftOps demo scenarios."""
    return list(SCENARIOS.keys())


def get_scenario_config(scenario_name: str) -> Dict[str, Any]:
    """Return a shallow copy of the configuration dictionary for a named scenario."""
    if scenario_name not in SCENARIOS:
        first_key = next(iter(SCENARIOS))
        return dict(SCENARIOS[first_key])
    return dict(SCENARIOS[scenario_name])


def get_preflight_preset_names() -> List[str]:
    """Return ordered list of Proactive Pre-flight schema manifest presets."""
    return list(PREFLIGHT_PRESETS.keys())


def get_webhook_preset_names() -> List[str]:
    """Return ordered list of Reactive Webhook failure log presets."""
    return list(WEBHOOK_PRESETS.keys())


def schema_to_display_rows(schema_map: Dict[str, TableSchema]) -> List[Dict[str, str]]:
    """Flatten TableSchema dictionary into human-readable table rows for display."""
    rows: List[Dict[str, str]] = []
    for table_name, table_schema in schema_map.items():
        for col_name, col in table_schema.columns.items():
            rows.append({
                "Table": table_name,
                "Column": col_name,
                "Data Type": col.data_type.upper(),
                "Nullable": "YES" if col.is_nullable else "NO",
            })
    return rows


def execute_dashboard_pipeline(
    scenario_name: str,
    custom_sql: Optional[str] = None,
    n_downstream: int = 1,
    use_mock_sandbox: bool = True,
) -> Dict[str, Any]:
    """Execute the full DriftOps pipeline for the selected Tab 1 scenario."""
    cfg = get_scenario_config(scenario_name)
    sql_to_repair = custom_sql if (custom_sql and custom_sql.strip()) else cfg["broken_sql"]
    mock_sandbox = cfg["mock_sandbox_result"] if use_mock_sandbox else None

    result = run_drift_repair_pipeline(
        broken_sql=sql_to_repair,
        old_column=cfg.get("old_column"),
        new_column=cfg.get("new_column"),
        model_name=cfg["model_name"],
        n_downstream=n_downstream,
        failure_class=cfg["failure_class"],
        payload=dict(cfg.get("payload", {})),
        source_type=cfg.get("source_type", "VARCHAR"),
        target_type=cfg.get("target_type", "VARCHAR"),
        mock_sandbox_result=mock_sandbox,
        enable_remediation=True,
        remediate_dry_run=True,
    )
    return result


def execute_preflight_scan(
    preset_name: str,
    n_downstream: int = 1,
    use_mock_sandbox: bool = True,
) -> Dict[str, Any]:
    """Run Proactive Pre-flight schema diff scan across a preset manifest pair."""
    if preset_name not in PREFLIGHT_PRESETS:
        preset_name = next(iter(PREFLIGHT_PRESETS))
    preset = PREFLIGHT_PRESETS[preset_name]

    mock_sandbox = (
        {
            "f_tests": 0.0,
            "total": 4,
            "passed": 4,
            "failed": 0,
            "port": 5433,
            "logs": ["PASS: Shadow sandbox verified pre-flight repair patch."],
        }
        if use_mock_sandbox
        else None
    )

    reports = run_preflight_pipeline(
        baseline_manifest=preset["baseline"],
        live_schema=preset["live"],
        model_sql_map=preset["model_sql_map"],
        n_downstream=n_downstream,
        mock_sandbox_result=mock_sandbox,
        enable_remediation=True,
        remediate_dry_run=True,
    )

    return {
        "preset_name": preset_name,
        "description": preset["description"],
        "baseline_rows": schema_to_display_rows(preset["baseline"]),
        "live_rows": schema_to_display_rows(preset["live"]),
        "reports": reports,
    }


def execute_webhook_simulation(
    error_message: str,
    model_name: str = "stg_customers",
    failed_sql: str = "SELECT id, customer_phone, email FROM raw.raw_customers",
    downstream_count: int = 1,
    use_mock_sandbox: bool = True,
) -> Dict[str, Any]:
    """Post a simulated failure payload in-process to /api/v1/webhook/failure."""
    from src.detector.webhook_server import local_simulation_client

    mock_sandbox = (
        {"f_tests": 0.0, "total": 4, "passed": 4, "failed": 0, "port": 5433}
        if use_mock_sandbox
        else None
    )

    request_body: Dict[str, Any] = {
        "pipeline_id": f"sim_webhook_{datetime.now().strftime('%H%M%S')}",
        "model_name": model_name,
        "failed_sql": failed_sql,
        "error_message": error_message,
        "source_table": "raw.raw_customers",
        "downstream_count": downstream_count,
        "metadata": {"orchestrator": "dashboard-simulation"},
    }

    # In-process call; any sandbox mock is injected server-side, never via the request body.
    with local_simulation_client(mock_sandbox_result=mock_sandbox) as (client, headers):
        response = client.post("/api/v1/webhook/failure", json=request_body, headers=headers)
    response.raise_for_status()
    return response.json()


def build_hard_gates_table(
    result: Dict[str, Any],
    c_ast_floor: float = 0.80,
) -> List[Dict[str, str]]:
    """Build structured rows summarizing the 3 deterministic Hard Safety Invariants."""
    f_tests = float(result.get("f_tests", 1.0))
    c_ast = float(result.get("c_ast", 0.0))
    ast_valid = bool(result.get("ast_rule_valid", False))

    return [
        {
            "Hard Safety Invariant": "1. Zero Shadow Sandbox Test Failures (F_tests == 0.0)",
            "Required Threshold": "0.00",
            "Observed Value": f"{f_tests:.2f} ({result.get('tests_passed', 0)}/{result.get('tests_total', 0)} passed)",
            "Gate Status": "PASS" if f_tests == 0.0 else "FAIL",
        },
        {
            "Hard Safety Invariant": f"2. Structural AST Confidence Floor (C_AST >= {c_ast_floor:.2f})",
            "Required Threshold": f">= {c_ast_floor:.2f}",
            "Observed Value": f"{c_ast:.2f}",
            "Gate Status": "PASS" if c_ast >= c_ast_floor else "FAIL",
        },
        {
            "Hard Safety Invariant": "3. AST Clause & Logic Integrity (ast_rule_valid == True)",
            "Required Threshold": "True",
            "Observed Value": str(ast_valid),
            "Gate Status": "PASS" if ast_valid else "FAIL",
        },
    ]


def format_tier_banner(tier: str, failure_class: str) -> Tuple[str, str]:
    """Return Streamlit banner severity level and executive message for a Decision Tier."""
    if tier == "TIER_1_AUTO_FIX":
        return (
            "success",
            f"TIER 1 (AUTO-FIX) APPROVED — Safe structural repair for `{failure_class}` verified and auto-merged cleanly.",
        )
    if tier == "TIER_2_ASSIST":
        return (
            "warning",
            f"TIER 2 (ASSIST) PR REVIEW — Repair for `{failure_class}` passed shadow tests; awaiting human sign-off on Pull Request.",
        )
    return (
        "error",
        f"TIER 3 (FALLBACK) HARD BLOCK — Automated repair halted for `{failure_class}`; escalated to Data Engineering via GitHub Issue.",
    )


def create_audit_entry(
    source_mode: str,
    model_name: str,
    failure_class: str,
    c_ast: float,
    risk_score: float,
    tier: str,
    action_type: str,
) -> Dict[str, Any]:
    """Build a normalized audit history entry for session tracking."""
    return {
        "Timestamp": datetime.now().strftime("%H:%M:%S"),
        "Source Mode": source_mode,
        "Model": model_name,
        "Drift Class": failure_class,
        "C_AST": round(float(c_ast), 2),
        "Risk Score (R)": round(float(risk_score), 2),
        "Tier": tier,
        "GitOps Action": action_type,
    }


# ==============================================================================
# Streamlit Web Application UI Renderer
# ==============================================================================

def _render_single_drift_tab(
    st: Any,
    use_mock_sandbox: bool,
    n_downstream: int,
) -> None:
    """Render Tab 1: Single-Drift Repair & Gate Studio."""
    scenario_names = get_scenario_names()
    col_sel, col_blast = st.columns([3, 2])
    with col_sel:
        selected_scenario = st.selectbox(
            "Schema Drift Scenario (7-Class Taxonomy)",
            options=scenario_names,
            index=0,
            key="tab1_scenario_select",
        )
    scenario_cfg = get_scenario_config(selected_scenario)

    with col_blast:
        st.info(scenario_cfg["description"])

    custom_sql = st.text_area(
        "Editable Model SQL Input",
        value=scenario_cfg["broken_sql"],
        height=150,
        key=f"sql_editor_{selected_scenario}",
        help="Modify the SQL query live and click Run to see AST synthesis & rule validation respond.",
    )

    run_clicked = st.button(
        "Run DriftOps Repair & Gate",
        type="primary",
        key="tab1_run_button",
    )

    with st.spinner("Running AST synthesis, shadow verification, and risk gates..."):
        res = execute_dashboard_pipeline(
            scenario_name=selected_scenario,
            custom_sql=custom_sql,
            n_downstream=n_downstream,
            use_mock_sandbox=use_mock_sandbox,
        )

    tier = res.get("tier", "TIER_3_FALLBACK")
    failure_class = res.get("failure_class", scenario_cfg["failure_class"])
    remediation = res.get("remediation") or {}
    git_patch = res.get("git_patch") or {}
    action_type = remediation.get("action_type", "N/A")

    # Record in session audit log on explicit button run or first load / scenario change
    last_key = f"{selected_scenario}:{n_downstream}:{use_mock_sandbox}"
    if run_clicked or st.session_state.get("last_tab1_run") != last_key:
        st.session_state["last_tab1_run"] = last_key
        st.session_state["audit_history"].append(
            create_audit_entry(
                source_mode="Studio (Single-Drift)",
                model_name=scenario_cfg["model_name"],
                failure_class=failure_class,
                c_ast=float(res.get("c_ast", 0.0)),
                risk_score=float(res.get("risk_score", 1.0)),
                tier=tier,
                action_type=action_type,
            )
        )
        if run_clicked:
            st.toast("Single-drift repair & gate completed.", icon="✅")

    # Decision Banner
    banner_level, banner_msg = format_tier_banner(tier, failure_class)
    getattr(st, banner_level)(banner_msg)

    # KPI Metrics Row
    c_ast = float(res.get("c_ast", 0.0))
    s_name = float(res.get("s_name", 0.0))
    t_compat = float(res.get("t_compat", 0.0))
    i_catalog = float(res.get("i_catalog", 0.0))
    passed = int(res.get("tests_passed", 0))
    total = int(res.get("tests_total", 0))
    f_tests = float(res.get("f_tests", 1.0))
    risk_score = float(res.get("risk_score", 1.0))
    d_impact = float(res.get("d_impact", 0.0))
    u_ast = float(res.get("u_ast", 0.0))
    t_risk = float(res.get("t_risk", 1.0 - t_compat))

    m1, m2, m3, m4 = st.columns(4)
    with m1:
        st.metric("C_AST Confidence", f"{c_ast:.2f}")
        st.caption(f"S_name={s_name:.2f} | T_compat={t_compat:.2f} | I_catalog={i_catalog:.2f}")
    with m2:
        st.metric("Sandbox Tests", f"{passed} / {total}")
        st.caption(f"F_tests Failure Ratio = {f_tests:.2f}")
    with m3:
        st.metric("Risk Score (R)", f"{risk_score:.2f}")
        st.caption(
            f"D_impact={d_impact:.2f} (n={n_downstream}) | U_ast={u_ast:.2f} | T_risk={t_risk:.2f}"
        )
    with m4:
        st.metric("GitOps Action", action_type)
        branch_lbl = git_patch.get("branch_name") or "No patch branch (Escalation)"
        st.caption(f"Branch: `{branch_lbl}`")

    # SQL Side-by-Side Comparison
    st.subheader("SQL Patch Synthesis & Comparison")
    sql_left, sql_right = st.columns(2)
    with sql_left:
        st.markdown("**Broken Upstream SQL**")
        st.code(res.get("broken_sql", ""), language="sql")
    with sql_right:
        st.markdown("**AST-Synthesized Patched SQL**")
        st.code(res.get("patched_sql", ""), language="sql")

    with st.expander("Unified Git Diff & GitHub PR/Issue Audit Payload", expanded=(tier != "TIER_1_AUTO_FIX")):
        if git_patch and git_patch.get("unified_diff"):
            st.markdown(f"**Target File:** `{git_patch.get('target_file', '')}`  |  **Fix Branch:** `{git_patch.get('branch_name', '')}`")
            st.code(git_patch["unified_diff"], language="diff")
        else:
            st.info("No Git branch or SQL diff generated (automated patching halted at Tier 3).")
        if remediation:
            st.markdown(f"**Action URL (Dry-Run):** [{remediation.get('html_url', '')}]({remediation.get('html_url', '')})")
            st.markdown(remediation.get("body_markdown", ""))

    # Safety Gates Breakdown
    st.subheader("Safety Gates & Scoring Breakdown")
    gates_left, gates_right = st.columns([3, 2])
    with gates_left:
        st.table(build_hard_gates_table(res))
    with gates_right:
        settings = get_settings()
        st.markdown("**Risk Score Breakdown**")
        st.markdown(
            "`R = 0.4·D_impact + 0.4·U_ast + 0.2·T_risk` — "
            f"Tier 1 if R < {settings.TIER_1_MAX_RISK:.2f}, Tier 2 if R < {settings.TIER_2_MAX_RISK:.2f}, "
            "Tier 3 otherwise. Hard gates and class overrides are checked first."
        )
        if res.get("hard_gates_passed"):
            breakdown = explain_risk_breakdown(
                d_impact=d_impact,
                c_ast=c_ast,
                t_compat=t_compat,
                c_ast_floor=settings.HARD_GATE_C_AST_FLOOR,
                w_d_impact=settings.RISK_WEIGHT_D_IMPACT,
                w_u_ast=settings.RISK_WEIGHT_U_AST,
                w_t_risk=settings.RISK_WEIGHT_T_RISK,
            )
            st.caption(breakdown["explanation"])
        else:
            st.caption("Hard gates failed: R is not used for routing (Tier 3 Fallback).")
        st.markdown("**Audit Reasons & Sandbox Output**")
        for r in res.get("reasons") or []:
            st.markdown(f"- {r}")
        if res.get("logs"):
            st.code("\n".join(str(x) for x in res["logs"]), language="text")


def _render_preflight_tab(
    st: Any,
    use_mock_sandbox: bool,
    n_downstream: int,
) -> None:
    """Render Tab 2: Proactive Pre-flight Monitor."""
    preset_names = get_preflight_preset_names()
    selected_preset = st.selectbox(
        "Warehouse Schema Drift Snapshot Preset",
        options=preset_names,
        index=0,
        key="tab2_preflight_preset",
    )
    preset_cfg = PREFLIGHT_PRESETS[selected_preset]
    st.info(preset_cfg["description"])

    col_base, col_live = st.columns(2)
    with col_base:
        st.markdown("**Baseline Manifest Schema (Expected Contract)**")
        st.table(schema_to_display_rows(preset_cfg["baseline"]))
    with col_live:
        st.markdown("**Live Upstream PostgreSQL Schema (`information_schema`)**")
        st.table(schema_to_display_rows(preset_cfg["live"]))

    if st.button("Run Pre-flight Scan", type="primary", key="tab2_scan_button"):
        scan_result = execute_preflight_scan(
            preset_name=selected_preset,
            n_downstream=n_downstream,
            use_mock_sandbox=use_mock_sandbox,
        )
        st.session_state["last_preflight_result"] = scan_result
        for report in scan_result["reports"]:
            p_res = report.get("pipeline_result") or {}
            rem = p_res.get("remediation") or {}
            st.session_state["audit_history"].append(
                create_audit_entry(
                    source_mode="Proactive Pre-flight",
                    model_name=report.get("model_name", "stg_model"),
                    failure_class=report.get("failure_class", "unknown"),
                    c_ast=float(p_res.get("c_ast", report.get("confidence", 0.0))),
                    risk_score=float(report.get("risk_score", 1.0)),
                    tier=str(report.get("tier", "TIER_3_FALLBACK")),
                    action_type=str(rem.get("action_type", "N/A")),
                )
            )
        st.toast(f"Detected {len(scan_result['reports'])} drift event(s).", icon="🔍")

    scan_out = st.session_state.get("last_preflight_result")
    if scan_out and scan_out.get("preset_name") == selected_preset:
        reports = scan_out["reports"]
        st.subheader(f"Detected Drift Discrepancies ({len(reports)})")
        for idx, report in enumerate(reports, 1):
            p_res = report.get("pipeline_result") or {}
            tier = report.get("tier", "TIER_3_FALLBACK")
            f_class = report.get("failure_class", "")
            rem = p_res.get("remediation") or {}
            git_patch = p_res.get("git_patch") or {}

            with st.container(border=True):
                st.markdown(f"#### Drift #{idx}: `{f_class}` on `{report.get('table_name')}` (Model: `{report.get('model_name')}`)")
                level, msg = format_tier_banner(tier, f_class)
                getattr(st, level)(msg)

                c1, c2, c3, c4 = st.columns(4)
                c1.metric("C_AST", f"{float(p_res.get('c_ast', 0.0)):.2f}")
                c2.metric("F_tests", f"{float(p_res.get('f_tests', 0.0)):.2f}")
                c3.metric("Risk Score (R)", f"{float(report.get('risk_score', 0.0)):.2f}")
                c4.metric("GitOps Action", rem.get("action_type", "N/A"))

                st.code(report.get("patched_sql", ""), language="sql")
                if git_patch and git_patch.get("unified_diff"):
                    st.caption(f"Branch: `{git_patch.get('branch_name')}`")


def _render_webhook_tab(
    st: Any,
    use_mock_sandbox: bool,
    n_downstream: int,
) -> None:
    """Render Tab 3: Reactive Webhook Simulator."""
    preset_names = get_webhook_preset_names()
    selected_preset = st.selectbox(
        "dbt / PostgreSQL Runtime Failure Preset",
        options=preset_names,
        index=0,
        key="tab3_webhook_preset",
    )
    preset = WEBHOOK_PRESETS[selected_preset]

    col_m, col_s = st.columns(2)
    with col_m:
        model_name = st.text_input("Target dbt Model", value=preset["model_name"], key=f"wh_model_{selected_preset}")
    with col_s:
        failed_sql = st.text_input("Failing SQL Query", value=preset["failed_sql"], key=f"wh_sql_{selected_preset}")

    error_msg = st.text_area(
        "Raw PostgreSQL / dbt Error Log (POST -> /api/v1/webhook/failure)",
        value=preset["error_message"],
        height=110,
        key=f"wh_err_{selected_preset}",
    )

    if st.button("Dispatch Failure Webhook", type="primary", key="tab3_webhook_button"):
        resp = execute_webhook_simulation(
            error_message=error_msg,
            model_name=model_name,
            failed_sql=failed_sql,
            downstream_count=n_downstream,
            use_mock_sandbox=use_mock_sandbox,
        )
        st.session_state["last_webhook_response"] = resp
        summary = resp.get("decision_summary") or {}
        rem = summary.get("remediation") or {}
        st.session_state["audit_history"].append(
            create_audit_entry(
                source_mode="Reactive Webhook",
                model_name=model_name,
                failure_class=resp.get("detected_class", "unknown_drift"),
                c_ast=float(summary.get("c_ast", 0.0)),
                risk_score=float(summary.get("risk_score", 1.0)),
                tier=str(summary.get("tier", "TIER_3_FALLBACK")),
                action_type=str(rem.get("action_type", "N/A")),
            )
        )
        st.toast(f"Webhook classified as {resp.get('detected_class')}", icon="⚡")

    wh_resp = st.session_state.get("last_webhook_response")
    if wh_resp:
        summary = wh_resp.get("decision_summary") or {}
        tier = summary.get("tier", "TIER_3_FALLBACK")
        detected_class = wh_resp.get("detected_class", "unknown_drift")
        rem = summary.get("remediation") or {}
        git_patch = summary.get("git_patch") or {}

        level, msg = format_tier_banner(tier, detected_class)
        getattr(st, level)(msg)

        w1, w2, w3, w4 = st.columns(4)
        w1.metric("Detected Class", detected_class)
        w2.metric("C_AST Score", f"{float(summary.get('c_ast', 0.0)):.2f}")
        w3.metric("Risk Score (R)", f"{float(summary.get('risk_score', 1.0)):.2f}")
        w4.metric("GitOps Action", rem.get("action_type", "N/A"))

        p_left, p_right = st.columns(2)
        with p_left:
            st.markdown("**Extracted Webhook Payload**")
            st.json(wh_resp.get("extracted_payload", {}))
        with p_right:
            st.markdown("**Synthesized Repair SQL**")
            st.code(summary.get("patched_sql", ""), language="sql")

        if git_patch and git_patch.get("unified_diff"):
            with st.expander("Webhook-Triggered Git Diff & PR Payload", expanded=False):
                st.code(git_patch["unified_diff"], language="diff")
                if rem:
                    st.markdown(f"**Target URL (Dry-Run):** `{rem.get('html_url', '')}`")


def render_dashboard() -> None:
    """Render the interactive multi-tab DriftOps Streamlit dashboard."""
    import streamlit as st

    st.set_page_config(
        page_title="DriftOps | Autonomous Schema Drift Gate",
        page_icon="🛡️",
        layout="wide",
    )

    st.session_state.setdefault("audit_history", [])

    st.markdown(
        """
        <style>
        .block-container { padding-top: 1.4rem; padding-bottom: 2rem; }
        div[data-testid="stMetric"] {
            background-color: rgba(148, 163, 184, 0.08);
            border: 1px solid rgba(148, 163, 184, 0.22);
            border-radius: 10px;
            padding: 12px 16px;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    # Sidebar Global Controls
    with st.sidebar:
        st.markdown("## 🛡️ DriftOps")
        st.caption("**Project ID:** `F26-176-DriftOps`  |  Autonomous Schema Drift Gate")
        st.divider()

        exec_mode = st.radio(
            "Sandbox Execution Mode",
            options=["Simulated Sandbox (Fast Demo)", "Live Docker Sandbox"],
            index=0,
            help="Simulated mode runs deterministic tests offline. Live Docker provisions a PostgreSQL 15 container.",
        )
        use_mock_sandbox = exec_mode == "Simulated Sandbox (Fast Demo)"

        n_downstream = st.slider(
            "Downstream Blast Radius (`n_downstream`)",
            min_value=1,
            max_value=10,
            value=1,
            help=(
                "Controls the logarithmic blast radius "
                "D_impact = min(1, log2(1 + n_downstream) / log2(1 + N_SAT)), N_SAT = 10, across all tabs."
            ),
        )

        st.divider()
        st.markdown("**System Architecture:**")
        st.caption("1. Dual-Mode Detector (`preflight` + `webhook`)")
        st.caption("2. AST Synthesizer (`sqlglot` + `C_AST`)")
        st.caption("3. Ephemeral Sandbox (`PostgreSQL 15` + `dbt`)")
        st.caption("4. Risk Gate & GitOps (`Tier 1 / 2 / 3`)")

    st.title("🛡️ DriftOps — Autonomous Schema Drift Repair & Verification Gate")

    tab1, tab2, tab3 = st.tabs([
        "🔧 Single-Drift Repair & Gate Studio",
        "🔍 Proactive Pre-flight Monitor",
        "⚡ Reactive Webhook Simulator",
    ])

    with tab1:
        _render_single_drift_tab(st, use_mock_sandbox=use_mock_sandbox, n_downstream=n_downstream)

    with tab2:
        _render_preflight_tab(st, use_mock_sandbox=use_mock_sandbox, n_downstream=n_downstream)

    with tab3:
        _render_webhook_tab(st, use_mock_sandbox=use_mock_sandbox, n_downstream=n_downstream)

    # --------------------------------------------------------------------------
    # Live Session Audit Log
    # --------------------------------------------------------------------------
    st.divider()
    log_col1, log_col2 = st.columns([5, 1])
    with log_col1:
        st.subheader("📋 Session Audit Log")
    with log_col2:
        if st.button("Clear Session Log", key="clear_audit_log"):
            st.session_state["audit_history"] = []
            st.rerun()

    history = st.session_state.get("audit_history", [])
    if history:
        st.dataframe(list(reversed(history)), use_container_width=True, hide_index=True)
    else:
        st.info("No repair runs recorded in this session yet.")


if __name__ == "__main__":
    render_dashboard()
