"""Reactive Webhook Interceptor for DriftOps.

FastAPI HTTP server listening for dbt execution failures dispatched by
orchestration engines (Airflow, Prefect, GitHub Actions, Dagster).
Parses PostgreSQL and dbt runtime error messages into canonical drift taxonomy
classes and triggers the verification & repair pipeline.

Project ID: F26-176-DriftOps
Module: src/detector/webhook_server.py
"""

from contextlib import contextmanager
import hmac
import re
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, Field

from src.config import get_settings

WEBHOOK_SECRET_HEADER = "X-DriftOps-Secret"


class WebhookFailurePayload(BaseModel):
    """Payload received from external orchestrators on dbt execution failure."""
    pipeline_id: str
    model_name: str
    failed_sql: str
    error_message: str
    source_table: str = "raw.raw_customers"
    downstream_count: int = 2
    metadata: Dict[str, Any] = Field(default_factory=dict)


class WebhookResponse(BaseModel):
    """Structured response acknowledging error ingestion and pipeline classification."""
    status: str
    pipeline_id: str
    detected_class: str
    extracted_payload: Dict[str, Any]
    decision_summary: Dict[str, Any]


def parse_dbt_postgres_error(error_message: str) -> Tuple[str, Dict[str, Any]]:
    """Parse PostgreSQL or dbt error log string and map to canonical failure taxonomy.

    Supported patterns:
    1. Missing column with Postgres hint:
       column "<old_col>" does not exist ... Perhaps you meant to reference the column "<new_col>"
       -> ("column_rename", {"old_col": old_col, "new_col": new_col})
    2. Missing column without hint:
       column "<col>" does not exist
       -> ("column_drop_add", {"dropped_columns": [col], "added_columns": []})
    3. Type mismatch:
       column "<col>" is of type <target_type> but expression is of type <source_type>
       or cannot cast type <source_type> to <target_type>
       -> ("type_shift", {"column_name": col, "baseline_type": <contract type>, "live_type": <new upstream type>})
    4. Nullability constraint:
       null value in column "<col>" ... violates not-null constraint
       -> ("nullability", {"column_name": col})
    5. Missing table/model:
       relation "<old_model>" does not exist
       -> ("model_rename", {"old_model_name": old_model, "new_model_name": ""})
    6. Uniqueness / grain violation:
       duplicate key value violates unique constraint or Got \\d+ results, configured to fail if != 0
       -> ("grain_violation", {"reason": error_message})
    7. Fallback for unrecognized errors:
       -> ("unknown_drift", {"raw_error": error_message})

    Args:
        error_message: Raw string of the database error or dbt test failure log.

    Returns:
        Tuple of (failure_class, extracted_payload_dict).
    """
    raw_msg = (error_message or "").strip()

    # Pattern 1: Missing column with Postgres hint (MUST precede generic column missing)
    rename_hint_match = re.search(
        r'column\s+["\'](?P<old_col>[^"\']+)["\']\s+does\s+not\s+exist.*?'
        r'perhaps\s+you\s+meant\s+to\s+reference\s+the\s+column\s+["\'](?P<new_col>[^"\']+)["\']',
        raw_msg,
        re.IGNORECASE | re.DOTALL,
    )
    if rename_hint_match:
        old_col = rename_hint_match.group("old_col")
        # Postgres often qualifies the hint ("raw_orders.order_total_amount"): keep the column name only
        new_col = rename_hint_match.group("new_col").split(".")[-1]
        return "column_rename", {
            "old_col": old_col,
            "new_col": new_col,
            "old_column": old_col,
            "new_column": new_col,
        }

    # Pattern 2: Missing column without hint
    missing_col_match = re.search(
        r'column\s+["\'](?P<col>[^"\']+)["\']\s+does\s+not\s+exist',
        raw_msg,
        re.IGNORECASE,
    )
    if missing_col_match:
        col = missing_col_match.group("col")
        return "column_drop_add", {
            "dropped_columns": [col],
            "added_columns": [],
        }

    # Pattern 3A: Type mismatch (column is of type X but expression is of type Y)
    type_mismatch_match = re.search(
        r'column\s+["\'](?P<col>[^"\']+)["\']\s+is\s+of\s+type\s+(?P<target_type>[^\s,;]+)\s+'
        r'but\s+expression\s+is\s+of\s+type\s+(?P<source_type>[^\s,;]+)',
        raw_msg,
        re.IGNORECASE,
    )
    if type_mismatch_match:
        # The column's declared type is the contract (baseline); the expression's
        # type is what upstream now delivers (live).
        baseline_t = type_mismatch_match.group("target_type")
        live_t = type_mismatch_match.group("source_type")
        return "type_shift", {
            "column_name": type_mismatch_match.group("col"),
            "baseline_type": baseline_t,
            "live_type": live_t,
            "source_type": baseline_t,
            "target_type": live_t,
        }

    # Pattern 3B: Type mismatch (cannot cast type X to Y)
    cannot_cast_match = re.search(
        r'cannot\s+cast\s+type\s+(?P<source_type>[^\s,;]+)\s+to\s+(?P<target_type>[^\s,;]+)',
        raw_msg,
        re.IGNORECASE,
    )
    if cannot_cast_match:
        # Check if a column name is mentioned in quotes in the message
        col_match = re.search(r'column\s+["\'](?P<col>[^"\']+)["\']', raw_msg, re.IGNORECASE)
        col_name = col_match.group("col") if col_match else ""
        # "cannot cast type X to Y": X is what the column now is (live),
        # Y is the type the model expects (baseline).
        baseline_t = cannot_cast_match.group("target_type")
        live_t = cannot_cast_match.group("source_type")
        return "type_shift", {
            "column_name": col_name,
            "baseline_type": baseline_t,
            "live_type": live_t,
            "source_type": baseline_t,
            "target_type": live_t,
        }

    # Pattern 4: Nullability constraint
    nullability_match = re.search(
        r'null\s+value\s+in\s+column\s+["\'](?P<col>[^"\']+)["\'].*?violates\s+not-null\s+constraint',
        raw_msg,
        re.IGNORECASE | re.DOTALL,
    )
    if nullability_match:
        return "nullability", {
            "column_name": nullability_match.group("col"),
        }

    # Pattern 5: Missing table/relation/model
    relation_match = re.search(
        r'relation\s+["\'](?P<model>[^"\']+)["\']\s+does\s+not\s+exist',
        raw_msg,
        re.IGNORECASE,
    )
    if relation_match:
        old_model = relation_match.group("model")
        return "model_rename", {
            "old_model_name": old_model,
            "new_model_name": "",
            "old_table_name": old_model,
        }

    # Pattern 6: Grain / Uniqueness violation
    grain_match = re.search(
        r'(duplicate\s+key\s+value\s+violates\s+unique\s+constraint|'
        r'Got\s+\d+\s+results,\s*configured\s+to\s+fail\s+if\s*!=\s*0|'
        r'violates\s+unique\s+constraint)',
        raw_msg,
        re.IGNORECASE,
    )
    if grain_match:
        return "grain_violation", {
            "reason": raw_msg,
        }

    # Pattern 7: Fallback for unrecognized error
    return "unknown_drift", {
        "raw_error": raw_msg,
    }


def make_pipeline_dispatcher(
    mock_sandbox_result: Optional[Dict[str, Any]] = None,
) -> Callable[..., Dict[str, Any]]:
    """Build a dispatcher that routes failures to src.orchestrator.runner.

    The sandbox mock can only be injected server-side (tests, local demos).
    It is never read from the request body, so a caller cannot skip
    shadow verification.
    """

    def dispatcher(
        payload: WebhookFailurePayload,
        detected_class: str,
        extracted_payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        from src.orchestrator.runner import run_drift_repair_pipeline

        old_col = extracted_payload.get("old_col", "")
        new_col = extracted_payload.get("new_col", "")

        try:
            pipeline_result = run_drift_repair_pipeline(
                broken_sql=payload.failed_sql,
                old_column=old_col,
                new_column=new_col,
                model_name=payload.model_name,
                n_downstream=payload.downstream_count,
                failure_class=detected_class,
                payload=extracted_payload,
                mock_sandbox_result=mock_sandbox_result,
            )
            return {
                "tier": pipeline_result.get("tier", "TIER_3_FALLBACK"),
                "risk_score": pipeline_result.get("risk_score", 1.0),
                "hard_gates_passed": pipeline_result.get("hard_gates_passed", False),
                "reasons": pipeline_result.get("reasons", []),
                "patched_sql": pipeline_result.get("patched_sql", ""),
                "c_ast": pipeline_result.get("c_ast", 0.0),
                "d_impact": pipeline_result.get("d_impact", 0.0),
                "u_ast": pipeline_result.get("u_ast", 1.0),
                "t_compat": pipeline_result.get("t_compat", 0.0),
                "t_risk": pipeline_result.get("t_risk", 1.0),
                "f_tests": pipeline_result.get("f_tests", 1.0),
                "tests_passed": pipeline_result.get("tests_passed", 0),
                "tests_total": pipeline_result.get("tests_total", 0),
                "ast_rule_valid": pipeline_result.get("ast_rule_valid", False),
                "git_patch": pipeline_result.get("git_patch"),
                "remediation": pipeline_result.get("remediation"),
            }
        except Exception as exc:
            return {
                "tier": "TIER_3_FALLBACK",
                "risk_score": 1.0,
                "hard_gates_passed": False,
                "reasons": [f"Pipeline execution error: {exc}"],
                "patched_sql": "",
                "c_ast": 0.0,
            }

    return dispatcher


# Production dispatcher: always runs the real shadow sandbox.
default_pipeline_dispatcher = make_pipeline_dispatcher(mock_sandbox_result=None)


def get_pipeline_dispatcher() -> Callable[..., Dict[str, Any]]:
    """Dependency provider for pipeline dispatcher."""
    return default_pipeline_dispatcher


def verify_webhook_secret(
    x_driftops_secret: Optional[str] = Header(default=None, alias=WEBHOOK_SECRET_HEADER),
) -> None:
    """Reject requests that do not carry the configured shared secret.

    Fails closed: if DRIFTOPS_WEBHOOK_SECRET is not configured, every request
    is refused rather than accepted unauthenticated.
    """
    expected = get_settings().DRIFTOPS_WEBHOOK_SECRET
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook secret is not configured (set DRIFTOPS_WEBHOOK_SECRET).",
        )
    if not x_driftops_secret or not hmac.compare_digest(
        x_driftops_secret.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Missing or invalid {WEBHOOK_SECRET_HEADER} header.",
        )


# ==============================================================================
# FastAPI Application Initialization
# ==============================================================================

app = FastAPI(
    title="DriftOps Reactive Webhook Interceptor",
    description="Captures production dbt & PostgreSQL failure logs and triggers autonomous repair gates.",
    version="1.0.0",
)


@app.get("/health", status_code=status.HTTP_200_OK)
def health_check() -> Dict[str, str]:
    """Health check endpoint to verify webhook server availability."""
    return {
        "status": "healthy",
        "service": "DriftOps Webhook Interceptor",
    }


@app.post(
    "/api/v1/webhook/failure",
    response_model=WebhookResponse,
    status_code=status.HTTP_200_OK,
)
def handle_pipeline_failure_webhook(
    payload: WebhookFailurePayload,
    _auth: None = Depends(verify_webhook_secret),
    dispatcher: Callable[..., Dict[str, Any]] = Depends(get_pipeline_dispatcher),
) -> WebhookResponse:
    """Ingest pipeline failure alert, classify error log, and dispatch repair gate."""
    detected_class, extracted_payload = parse_dbt_postgres_error(payload.error_message)

    decision_summary = dispatcher(
        payload=payload,
        detected_class=detected_class,
        extracted_payload=extracted_payload,
    )

    return WebhookResponse(
        status="processed",
        pipeline_id=payload.pipeline_id,
        detected_class=detected_class,
        extracted_payload=extracted_payload,
        decision_summary=decision_summary,
    )


@contextmanager
def local_simulation_client(
    mock_sandbox_result: Optional[Dict[str, Any]] = None,
) -> Iterator[Tuple[Any, Dict[str, str]]]:
    """In-process client for the CLI demo and dashboard simulation.

    Calls the app directly (no network), sends the configured secret when one
    exists, and only bypasses the secret check when none is configured, since
    the call never leaves this process. A sandbox mock, if any, is injected
    server-side through the dispatcher dependency, never through the request.

    Yields:
        (TestClient, headers) to use for POST /api/v1/webhook/failure.
    """
    from fastapi.testclient import TestClient

    previous = dict(app.dependency_overrides)
    secret = get_settings().DRIFTOPS_WEBHOOK_SECRET
    headers: Dict[str, str] = {WEBHOOK_SECRET_HEADER: secret} if secret else {}
    try:
        app.dependency_overrides[get_pipeline_dispatcher] = lambda: make_pipeline_dispatcher(
            mock_sandbox_result
        )
        if not secret:
            app.dependency_overrides[verify_webhook_secret] = lambda: None
        yield TestClient(app), headers
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
