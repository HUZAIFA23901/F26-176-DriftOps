"""End-to-End Pipeline Orchestrator for DriftOps.

Coordinates the end-to-end verification and repair lifecycle across all drift classes:
1. AST Candidate Patch Synthesis (Class 1-5 via Unified Synthesizer)
2. Confidence Score (C_AST) Calculation
3. AST Safety Rule Validation
4. Ephemeral Docker Sandbox Execution & dbt Testing
5. Deterministic Risk Gate Evaluation & Tier Routing
6. Proactive Pre-flight Schema Drift Detection & Multi-Model Repair

Project ID: F26-176-DriftOps
Module: src/orchestrator/runner.py
"""

import os
import re
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2 import sql as pg_sql
import sqlglot
from sqlglot import exp

from src.compiler.ast_parser import repair_column_rename
from src.compiler.synthesizer import synthesize_repair_patch
from src.compiler.cast_calculator import (
    AMBIGUITY_MARGIN,
    AMBIGUITY_PENALTY,
    AMBIGUITY_REASON,
    calculate_name_similarity,
    calculate_type_compatibility,
    calculate_catalog_invariant,
    compute_c_ast,
)
from src.compiler.rules import validate_ast_rules
from src.sandbox.container_manager import SandboxContainer
from src.sandbox.dbt_runner import run_dbt_tests
from src.gate.decision_engine import evaluate_patch_tier, ExecutionTier
from src.gate.hard_gates import check_class_override
from src.gate.risk_calculator import calculate_d_impact
from src.config import get_settings
from src.detector.preflight import detect_schema_drift, TableSchema, DriftEvent
from src.remediation import apply_sql_patch_to_branch, execute_github_remediation


_SAFE_TYPE = re.compile(r"^[A-Za-z][A-Za-z ]*(\(\d+(\s*,\s*\d+)?\))?$")


def _source_table(sql_text: str, dialect: str = "postgres") -> Optional[List[str]]:
    """Return [schema, table] (or [table]) of the first table a query reads from."""
    try:
        table = sqlglot.parse_one(sql_text, read=dialect).find(exp.Table)
    except Exception:
        return None
    if table is None or not table.name:
        return None
    return [table.db, table.name] if table.db else [table.name]


def _qualified(parts: List[str]) -> Any:
    return pg_sql.SQL(".").join(pg_sql.Identifier(p) for p in parts)


def _simulate_upstream_drift(
    cur: Any,
    failure_class: str,
    broken_sql: str,
    payload: Dict[str, Any],
    old_column: str,
    new_column: str,
    live_type: str,
    dialect: str = "postgres",
) -> List[str]:
    """Apply the drift under test to the freshly seeded shadow warehouse (best effort).

    The sandbox is seeded with the baseline schema (testbed/init.sql); this
    changes the table the model reads from so the candidate patch is tested
    against the drifted schema. Identifiers are quoted with psycopg2.sql and
    types are checked against a strict pattern, because they can come from a
    webhook payload. Each statement runs in its own savepoint so one failure
    does not abort the transaction.

    Returns:
        Log lines describing what was applied or skipped.
    """
    norm = (failure_class or "").strip().lower()
    table = _source_table(broken_sql, dialect)
    statements: List[Any] = []

    if norm in ("column_rename", "class1_rename", "class_1", "rename"):
        if table and old_column and new_column and old_column.lower() != new_column.lower():
            statements.append(pg_sql.SQL("ALTER TABLE {} RENAME COLUMN {} TO {}").format(
                _qualified(table), pg_sql.Identifier(old_column), pg_sql.Identifier(new_column)))
    elif norm in ("type_shift", "class2_type_shift", "type_narrowing", "type_widening"):
        col = payload.get("column_name") or payload.get("column") or ""
        if table and col and live_type and _SAFE_TYPE.match(live_type):
            statements.append(pg_sql.SQL("ALTER TABLE {} ALTER COLUMN {} TYPE {} USING {}::{}").format(
                _qualified(table), pg_sql.Identifier(col), pg_sql.SQL(live_type),
                pg_sql.Identifier(col), pg_sql.SQL(live_type)))
    elif norm in ("column_drop_add", "class3_column_drop_add", "column_drop", "column_add"):
        dropped = payload.get("dropped_columns") or []
        added = payload.get("added_columns") or []
        for col in [dropped] if isinstance(dropped, str) else dropped:
            if table:
                statements.append(pg_sql.SQL("ALTER TABLE {} DROP COLUMN IF EXISTS {}").format(
                    _qualified(table), pg_sql.Identifier(col)))
        for col in [added] if isinstance(added, str) else added:
            if table:
                statements.append(pg_sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS {} TEXT").format(
                    _qualified(table), pg_sql.Identifier(col)))
    elif norm in ("nullability", "nullability_shift", "nullability_change", "class4_nullability"):
        col = payload.get("column_name") or old_column
        if table and col:
            statements.append(pg_sql.SQL("ALTER TABLE {} ALTER COLUMN {} DROP NOT NULL").format(
                _qualified(table), pg_sql.Identifier(col)))
    elif norm in ("model_rename", "class5_model_rename"):
        old_rel = payload.get("old_model_name") or ""
        new_rel = payload.get("new_model_name") or payload.get("new_table_name") or ""
        old_parts = _source_table(f"SELECT 1 FROM {old_rel}", dialect) if old_rel else table
        new_name = new_rel.split(".")[-1] if new_rel else ""
        if old_parts and new_name:
            statements.append(pg_sql.SQL("ALTER TABLE {} RENAME TO {}").format(
                _qualified(old_parts), pg_sql.Identifier(new_name)))

    logs: List[str] = []
    for stmt in statements:
        text = stmt.as_string(cur)
        cur.execute("SAVEPOINT drift_sim;")
        try:
            cur.execute(stmt)
            cur.execute("RELEASE SAVEPOINT drift_sim;")
            logs.append(f"Simulated upstream drift: {text}")
        except Exception as exc:
            cur.execute("ROLLBACK TO SAVEPOINT drift_sim;")
            logs.append(f"Drift simulation skipped ({text}): {exc}".strip())
    return logs


def _attach_remediation(
    result: Dict[str, Any],
    model_name: str,
    broken_sql: str,
    patched_sql: str,
    failure_class: str,
    enable_remediation: bool,
    remediate_dry_run: bool,
    models_dir: str,
    repo_dir: str,
) -> Dict[str, Any]:
    """Execute Git + GitHub remediation workflow based on routed execution tier."""
    if not enable_remediation:
        return result

    tier_str = result.get("tier", ExecutionTier.TIER_3_FALLBACK.value)
    git_patch_obj = None

    has_change = (patched_sql or "").strip() != (broken_sql or "").strip()
    if has_change and tier_str in (ExecutionTier.TIER_1_AUTO_FIX.value, ExecutionTier.TIER_2_ASSIST.value):
        git_patch_obj = apply_sql_patch_to_branch(
            model_name=model_name,
            old_sql=broken_sql,
            patched_sql=patched_sql,
            failure_class=failure_class,
            models_dir=models_dir,
            repo_dir=repo_dir,
            dry_run=remediate_dry_run,
        )

    remediation_obj = execute_github_remediation(
        pipeline_result=result,
        git_patch=git_patch_obj,
        dry_run=remediate_dry_run,
    )

    result["git_patch"] = git_patch_obj.to_dict() if git_patch_obj else None
    result["remediation"] = remediation_obj.to_dict()
    return result


def run_drift_repair_pipeline(
    broken_sql: str,
    old_column: Optional[str] = None,
    new_column: Optional[str] = None,
    model_name: str = "stg_customers",
    n_downstream: int = 1,
    failure_class: str = "column_rename",
    payload: Optional[Dict[str, Any]] = None,
    source_type: str = "VARCHAR",
    target_type: str = "VARCHAR",
    attnum_match: bool = True,
    project_dir: str = "testbed",
    init_sql_path: str = "testbed/init.sql",
    select: Optional[str] = None,
    mock_sandbox_result: Optional[Dict[str, Any]] = None,
    candidate_patch_override: Optional[str] = None,
    dialect: str = "postgres",
    enable_remediation: bool = True,
    remediate_dry_run: bool = True,
    models_dir: str = "testbed/models",
    repo_dir: str = ".",
) -> Dict[str, Any]:
    """Execute the complete DriftOps inline repair and verification gate pipeline.

    Args:
        broken_sql: Original dbt SQL model query that failed due to schema drift.
        old_column: Column name in the model that drifted or failed.
        new_column: Discovered replacement column in the upstream relation.
        model_name: Model identifier (default: "stg_customers").
        n_downstream: Count of downstream dependent models in the dbt DAG.
        failure_class: Schema failure diagnostic class (default: "column_rename").
        payload: Parameters required by the underlying repair synthesizer.
        source_type: Original data type in model schema.
        target_type: Discovered upstream data type.
        attnum_match: Whether catalog ordinal match is preserved.
        project_dir: Path to the target dbt project directory.
        init_sql_path: Path to database bootstrap script.
        select: Optional dbt test selection filter.
        mock_sandbox_result: Optional pre-configured test results dictionary for testing.
        candidate_patch_override: Optional explicit candidate SQL to bypass auto-generation for testing.
        dialect: SQL dialect for AST parsing and generation (default: "postgres").

    Returns:
        Structured result payload containing the repair status, scores, gate evaluation,
        and execution diagnostics.
    """
    norm_class = (failure_class or "column_rename").strip().lower()

    # --------------------------------------------------------------------------
    # Fast-Path for Unrepairable / Non-AST Classes (Class 6 & 7 & Unknown)
    # --------------------------------------------------------------------------
    unrepairable_classes = (
        "grain_violation",
        "class7_grain_violation",
        "semantic_shift",
        "class6_semantic_shift",
        "unknown_drift",
    )
    if norm_class in unrepairable_classes:
        d_impact = calculate_d_impact(n_downstream, n_sat=get_settings().D_IMPACT_N_SAT)
        fallback_result: Dict[str, Any] = {
            "broken_sql": broken_sql,
            "patched_sql": broken_sql,
            "model_name": model_name,
            "failure_class": failure_class,
            "payload": payload or {},
            "old_column": old_column or "",
            "new_column": new_column or "",
            "c_ast": 0.0,
            "s_name": 0.0,
            "t_compat": 0.0,
            "i_catalog": 0.0,
            "ast_rule_valid": False,
            "f_tests": 1.0,
            "tests_total": 0,
            "tests_passed": 0,
            "tests_failed": 0,
            "d_impact": d_impact,
            "risk_score": 1.0,
            "tier": ExecutionTier.TIER_3_FALLBACK.value,
            "hard_gates_passed": False,
            "class_override": False,
            "reasons": [
                f"Deterministic AST repair cannot resolve failure class '{failure_class}'; human engineering investigation required (Tier 3 Fallback)."
            ],
            "logs": [f"Unrepairable schema drift class encountered: {failure_class}"],
            "sandbox_port": 0,
        }
        return _attach_remediation(
            result=fallback_result,
            model_name=model_name,
            broken_sql=broken_sql,
            patched_sql=broken_sql,
            failure_class=failure_class,
            enable_remediation=enable_remediation,
            remediate_dry_run=remediate_dry_run,
            models_dir=models_dir,
            repo_dir=repo_dir,
        )

    # --------------------------------------------------------------------------
    # Step 1: Normalization & Payload Assembly
    # --------------------------------------------------------------------------
    effective_payload = dict(payload) if payload else {}

    if old_column:
        effective_payload.setdefault("old_column", old_column)
        effective_payload.setdefault("old_col", old_column)
    elif "old_col" in effective_payload:
        effective_payload.setdefault("old_column", effective_payload["old_col"])
    elif "old_column" in effective_payload:
        effective_payload.setdefault("old_col", effective_payload["old_column"])

    if new_column:
        effective_payload.setdefault("new_column", new_column)
        effective_payload.setdefault("new_col", new_column)
    elif "new_col" in effective_payload:
        effective_payload.setdefault("new_column", effective_payload["new_col"])
    elif "new_column" in effective_payload:
        effective_payload.setdefault("new_col", effective_payload["new_column"])

    if "source_type" not in effective_payload:
        effective_payload["source_type"] = source_type
    if "target_type" not in effective_payload:
        effective_payload["target_type"] = target_type

    # Extract normalized identifiers
    old_col_val = (
        effective_payload.get("old_column")
        or effective_payload.get("old_col")
        or effective_payload.get("column_name")
        or old_column
        or ""
    )
    new_col_val = (
        effective_payload.get("new_column")
        or effective_payload.get("new_col")
        or new_column
        or ""
    )
    src_t = effective_payload.get("source_type", source_type)
    tgt_t = effective_payload.get("target_type", target_type)
    # Class 2 semantics: baseline = type downstream models expect,
    # live = type the upstream column has now (legacy: source=baseline, target=live).
    baseline_t = effective_payload.get("baseline_type") or src_t
    live_t = effective_payload.get("live_type") or tgt_t

    # --------------------------------------------------------------------------
    # Step 2: AST Candidate Patch Synthesis
    # --------------------------------------------------------------------------
    if candidate_patch_override is not None:
        patched_sql = candidate_patch_override
        requires_tier2_override = check_class_override(failure_class)
    else:
        patched_sql, requires_tier2_override = synthesize_repair_patch(
            broken_sql=broken_sql,
            failure_class=failure_class,
            payload=effective_payload,
            dialect=dialect,
        )

    # --------------------------------------------------------------------------
    # Step 2b: Class 4 without an engineer-chosen default -> human review, no patch
    # --------------------------------------------------------------------------
    nullability_classes = (
        "nullability",
        "nullability_shift",
        "nullability_change",
        "class4_nullability",
        "class_4",
        "class4",
    )
    if (
        norm_class in nullability_classes
        and candidate_patch_override is None
        and patched_sql == broken_sql
    ):
        col_label = effective_payload.get("column_name") or old_col_val or "<column>"
        no_patch_result: Dict[str, Any] = {
            "broken_sql": broken_sql,
            "patched_sql": broken_sql,
            "model_name": model_name,
            "failure_class": failure_class,
            "payload": effective_payload,
            "old_column": old_col_val,
            "new_column": new_col_val,
            "c_ast": 0.0,
            "s_name": 0.0,
            "t_compat": 0.0,
            "i_catalog": 0.0,
            "ast_rule_valid": False,
            "f_tests": 1.0,
            "tests_total": 0,
            "tests_passed": 0,
            "tests_failed": 0,
            "d_impact": calculate_d_impact(n_downstream, n_sat=get_settings().D_IMPACT_N_SAT),
            "risk_score": 1.0,
            "tier": ExecutionTier.TIER_2_ASSIST.value,
            "hard_gates_passed": False,
            "class_override": True,
            "reasons": [
                f"Column '{col_label}' became NULLABLE upstream. DriftOps does not synthesize a default "
                "value: a generated COALESCE would make not_null tests pass by construction. "
                "Mandatory Tier 2 Assist override: an engineer must choose how NULLs are handled "
                "(explicit default, filter, or relaxing the contract)."
            ],
            "logs": ["Sandbox skipped: no candidate patch to verify."],
            "sandbox_port": 0,
            "patch_synthesized": False,
        }
        return _attach_remediation(
            result=no_patch_result,
            model_name=model_name,
            broken_sql=broken_sql,
            patched_sql=broken_sql,
            failure_class=failure_class,
            enable_remediation=enable_remediation,
            remediate_dry_run=remediate_dry_run,
            models_dir=models_dir,
            repo_dir=repo_dir,
        )

    # --------------------------------------------------------------------------
    # Step 3: AST Confidence Computation (C_AST)
    # --------------------------------------------------------------------------
    rename_ambiguous = False
    unknown_target_reason = ""
    if norm_class in ("column_rename", "class1_rename", "class_1", "rename"):
        # Pre-flight detection flags renames whose runner-up candidate scored within 0.05
        rename_ambiguous = bool(effective_payload.get("ambiguous_rename", False))
        s_name = calculate_name_similarity(old_col_val, new_col_val)
        t_compat = calculate_type_compatibility(src_t, tgt_t)
        i_catalog = calculate_catalog_invariant(attnum_match)
        c_ast = compute_c_ast(
            old_name=old_col_val,
            new_name=new_col_val,
            source_type=src_t,
            target_type=tgt_t,
            attnum_match=attnum_match,
            ambiguous=rename_ambiguous,
        )
    elif norm_class in ("type_shift", "class2_type_shift", "type_narrowing", "type_widening"):
        s_name = 1.0
        # Compatibility of the cast actually applied: live -> baseline
        t_compat = calculate_type_compatibility(live_t, baseline_t)
        i_catalog = calculate_catalog_invariant(attnum_match)
        c_ast = round(0.4 * s_name + 0.4 * t_compat + 0.2 * i_catalog, 4)
    elif norm_class in nullability_classes:
        s_name = 1.0
        t_compat = 1.0
        i_catalog = 1.0
        c_ast = float(effective_payload.get("confidence", 1.0))
    elif norm_class in ("column_drop_add", "class3_column_drop_add", "column_drop", "column_add"):
        s_name = 1.0
        t_compat = 1.0
        i_catalog = 1.0
        c_ast = float(effective_payload.get("confidence", 1.0))
    elif norm_class in ("model_rename", "class5_model_rename"):
        old_m = effective_payload.get("old_model_name") or effective_payload.get("old_table_name") or ""
        new_m = effective_payload.get("new_model_name") or effective_payload.get("new_table_name") or ""
        t_compat = 1.0
        i_catalog = 1.0
        if old_m and new_m:
            s_name = calculate_name_similarity(old_m, new_m)
            c_ast = float(effective_payload.get("confidence", round(0.4 * s_name + 0.6, 4)))
        else:
            # The replacement relation is unknown (e.g. 'relation "x" does not exist' with no
            # hint): there is nothing safe to point the query at, so no patch and C_AST = 0.
            s_name = 0.0
            c_ast = 0.0
            patched_sql = broken_sql
            unknown_target_reason = (
                f"Upstream relation '{old_m or '?'}' is missing and no replacement relation is known; "
                "no automated patch was generated."
            )
    else:
        s_name = 1.0
        t_compat = 1.0
        i_catalog = 1.0
        c_ast = float(effective_payload.get("confidence", 0.85))

    # --------------------------------------------------------------------------
    # Step 4: AST Rule Validation
    # --------------------------------------------------------------------------
    ast_rule_valid = validate_ast_rules(
        original_sql=broken_sql,
        patched_sql=patched_sql,
        dialect=dialect,
        failure_class=failure_class,
    )

    # --------------------------------------------------------------------------
    # Step 5: Ephemeral Sandbox Execution & dbt Testing
    # --------------------------------------------------------------------------
    sandbox_port = 0
    execution_logs: List[str] = []

    if mock_sandbox_result is not None:
        f_tests = float(mock_sandbox_result.get("f_tests", 0.0))
        tests_total = int(mock_sandbox_result.get("total", 4))
        tests_passed = int(mock_sandbox_result.get("passed", 4))
        tests_failed = int(mock_sandbox_result.get("failed", 0))
        sandbox_port = int(mock_sandbox_result.get("port", 5432))
        execution_logs = mock_sandbox_result.get("logs", ["Mock sandbox run completed successfully."])
    else:
        try:
            with SandboxContainer(db_name="shadow_drift_db") as sandbox:
                sandbox_port = sandbox.host_port or 0

                with psycopg2.connect(
                    host=sandbox.connection_params["host"],
                    port=sandbox.connection_params["port"],
                    user=sandbox.connection_params["user"],
                    password=sandbox.connection_params["password"],
                    dbname=sandbox.connection_params["dbname"],
                ) as conn:
                    with conn.cursor() as cur:
                        if init_sql_path and os.path.exists(init_sql_path):
                            with open(init_sql_path, "r", encoding="utf-8") as f:
                                cur.execute(f.read())

                        # Change the seeded baseline into the drifted upstream schema
                        drift_logs = _simulate_upstream_drift(
                            cur,
                            failure_class=failure_class,
                            broken_sql=broken_sql,
                            payload=effective_payload,
                            old_column=old_col_val,
                            new_column=new_col_val,
                            live_type=str(live_t or ""),
                            dialect=dialect,
                        )

                        # Deploy candidate patch view
                        cur.execute("CREATE SCHEMA IF NOT EXISTS analytics;")
                        target_relation = model_name if "." in model_name else f"analytics.{model_name}"
                        cur.execute(f"DROP VIEW IF EXISTS {target_relation} CASCADE;")
                        cur.execute(f"DROP TABLE IF EXISTS {target_relation} CASCADE;")
                        clean_patch = patched_sql.strip().rstrip(";")
                        cur.execute(f"CREATE VIEW {target_relation} AS {clean_patch};")

                        # Build the downstream customers mart when the customers model is under test
                        if target_relation == "analytics.stg_customers":
                            cur.execute("SAVEPOINT build_mart;")
                            try:
                                cur.execute(
                                    "CREATE TABLE IF NOT EXISTS analytics.customers AS "
                                    "SELECT customer_id, customer_phone, email, created_at FROM analytics.stg_customers;"
                                )
                                cur.execute("RELEASE SAVEPOINT build_mart;")
                            except Exception:
                                cur.execute("ROLLBACK TO SAVEPOINT build_mart;")

                    conn.commit()

                # Execute dbt tests in shadow database
                dbt_run = run_dbt_tests(
                    target_config=sandbox.connection_params,
                    project_dir=project_dir,
                    select=select or model_name,
                )
                f_tests = dbt_run["f_tests"]
                tests_total = dbt_run["total"]
                tests_passed = dbt_run["passed"]
                tests_failed = dbt_run["failed"]
                execution_logs = drift_logs + list(dbt_run["logs"])
        except Exception as exc:
            f_tests = 1.0
            tests_total = 0
            tests_passed = 0
            tests_failed = 1
            execution_logs = [f"Ephemeral sandbox execution encountered error: {exc}"]

    # --------------------------------------------------------------------------
    # Step 6: Risk Gating & Tier Decision
    # --------------------------------------------------------------------------
    decision = evaluate_patch_tier(
        f_tests=f_tests,
        c_ast=c_ast,
        ast_rule_valid=ast_rule_valid,
        n_downstream=n_downstream,
        failure_class=failure_class,
        t_compat=t_compat,
    )

    class_override_active = decision.class_override or requires_tier2_override
    tier_str = decision.tier.value if hasattr(decision.tier, "value") else str(decision.tier)
    reasons = list(decision.reasons)
    if unknown_target_reason:
        reasons.append(unknown_target_reason)
    if rename_ambiguous:
        reasons.append(
            f"{AMBIGUITY_REASON}: runner-up '{effective_payload.get('runner_up_column', '?')}' scored within "
            f"{AMBIGUITY_MARGIN:.2f} of '{new_col_val}'; C_AST multiplied by {AMBIGUITY_PENALTY:.2f}"
        )

    # If hard gates passed and tier2 override is triggered, enforce TIER_2_ASSIST
    if decision.hard_gates_passed and class_override_active:
        tier_str = ExecutionTier.TIER_2_ASSIST.value
        if not decision.class_override:
            reasons.append(
                f"Mandatory Tier 2 Assist override triggered by failure class '{failure_class}' structural constraints"
            )

    result: Dict[str, Any] = {
        "broken_sql": broken_sql,
        "patched_sql": patched_sql,
        "model_name": model_name,
        "failure_class": failure_class,
        "payload": effective_payload,
        "old_column": old_col_val,
        "new_column": new_col_val,
        "c_ast": c_ast,
        "s_name": s_name,
        "t_compat": t_compat,
        "i_catalog": i_catalog,
        "ast_rule_valid": ast_rule_valid,
        "f_tests": f_tests,
        "tests_total": tests_total,
        "tests_passed": tests_passed,
        "tests_failed": tests_failed,
        "d_impact": decision.d_impact,
        "u_ast": decision.u_ast,
        "t_risk": decision.t_risk,
        "risk_score": decision.risk_score,
        "tier": tier_str,
        "hard_gates_passed": decision.hard_gates_passed,
        "class_override": class_override_active,
        "reasons": reasons,
        "logs": execution_logs,
        "sandbox_port": sandbox_port,
    }

    return _attach_remediation(
        result=result,
        model_name=model_name,
        broken_sql=broken_sql,
        patched_sql=patched_sql,
        failure_class=failure_class,
        enable_remediation=enable_remediation,
        remediate_dry_run=remediate_dry_run,
        models_dir=models_dir,
        repo_dir=repo_dir,
    )


def run_preflight_pipeline(
    baseline_manifest: Dict[str, Any],
    live_schema: Dict[str, Any],
    model_sql_map: Dict[str, str],
    n_downstream: int = 1,
    mock_sandbox_result: Optional[Dict[str, Any]] = None,
    project_dir: str = "testbed",
    init_sql_path: str = "testbed/init.sql",
    enable_remediation: bool = True,
    remediate_dry_run: bool = True,
    models_dir: str = "testbed/models",
    repo_dir: str = ".",
) -> List[Dict[str, Any]]:
    """Proactive pre-flight drift detection and repair pipeline.

    Compares baseline manifest against live database schema snapshot,
    detects drift events across all supported classes, maps them to dbt models,
    and executes the repair and verification pipeline.

    Args:
        baseline_manifest: Stored baseline TableSchema manifest dict.
        live_schema: Live snapshot TableSchema dict.
        model_sql_map: Mapping of model names (or table identifiers) to broken/unrepaired SQL queries.
        n_downstream: Impacted downstream count for risk score calculation.
        mock_sandbox_result: Optional mock sandbox test results for deterministic testing.
        project_dir: Path to dbt project directory.
        init_sql_path: Path to database bootstrap script.

    Returns:
        List of repair report dictionaries for all detected drift events.
    """
    # Normalize baseline manifest to TableSchema objects
    norm_baseline: Dict[str, TableSchema] = {}
    for tbl, data in baseline_manifest.items():
        if isinstance(data, TableSchema):
            norm_baseline[tbl] = data
        elif isinstance(data, dict):
            norm_baseline[tbl] = TableSchema.from_dict(data)

    # Normalize live schema to TableSchema objects
    norm_live: Dict[str, TableSchema] = {}
    for tbl, data in live_schema.items():
        if isinstance(data, TableSchema):
            norm_live[tbl] = data
        elif isinstance(data, dict):
            norm_live[tbl] = TableSchema.from_dict(data)

    # Detect schema drift discrepancies
    drift_events: List[DriftEvent] = detect_schema_drift(
        baseline_manifest=norm_baseline,
        live_schema=norm_live,
    )

    reports: List[Dict[str, Any]] = []

    for event in drift_events:
        matched_model_name: Optional[str] = None
        broken_sql: Optional[str] = None

        # Strategy 1: Exact match on event.table_name
        if event.table_name in model_sql_map:
            matched_model_name = event.table_name
            broken_sql = model_sql_map[event.table_name]
        else:
            # Strategy 2: Simple table name without schema prefix
            simple_table = event.table_name.split(".")[-1]
            if simple_table in model_sql_map:
                matched_model_name = simple_table
                broken_sql = model_sql_map[simple_table]
            else:
                # Strategy 3: Check if model name or query references the table
                for m_name, sql in model_sql_map.items():
                    if (
                        simple_table in m_name
                        or m_name in event.table_name
                        or simple_table in sql
                    ):
                        matched_model_name = m_name
                        broken_sql = sql
                        break

        # Fallback to single model if only one model is registered
        if broken_sql is None and len(model_sql_map) == 1:
            matched_model_name = next(iter(model_sql_map))
            broken_sql = model_sql_map[matched_model_name]

        if broken_sql is None:
            reports.append({
                "table_name": event.table_name,
                "failure_class": event.failure_class,
                "confidence": event.confidence,
                "payload": event.payload,
                "model_name": matched_model_name or event.table_name,
                "tier": ExecutionTier.TIER_3_FALLBACK.value,
                "risk_score": 1.0,
                "hard_gates_passed": False,
                "reasons": list(event.reasons)
                + [f"No matching dbt model SQL found for drifted table '{event.table_name}'"],
                "pipeline_result": {},
            })
            continue

        # Execute repair pipeline
        pipeline_result = run_drift_repair_pipeline(
            broken_sql=broken_sql,
            model_name=matched_model_name or "stg_model",
            n_downstream=n_downstream,
            failure_class=event.failure_class,
            payload=event.payload,
            mock_sandbox_result=mock_sandbox_result,
            project_dir=project_dir,
            init_sql_path=init_sql_path,
            enable_remediation=enable_remediation,
            remediate_dry_run=remediate_dry_run,
            models_dir=models_dir,
            repo_dir=repo_dir,
        )

        report_entry = {
            "table_name": event.table_name,
            "failure_class": event.failure_class,
            "confidence": event.confidence,
            "payload": event.payload,
            "model_name": matched_model_name or "stg_model",
            "pipeline_result": pipeline_result,
            "tier": pipeline_result.get("tier"),
            "patched_sql": pipeline_result.get("patched_sql"),
            "risk_score": pipeline_result.get("risk_score"),
            "hard_gates_passed": pipeline_result.get("hard_gates_passed"),
            "reasons": pipeline_result.get("reasons", []),
        }
        reports.append(report_entry)

    return reports
