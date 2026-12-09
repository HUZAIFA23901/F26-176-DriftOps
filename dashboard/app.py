"""Streamlit dashboard for DriftOps.

Four tabs, each showing results the same way (decision card, three key
numbers, the SQL change, then details on demand):
- Repair: run any of the 7 drift-class scenarios (SQL editable)
- Pre-flight scan: compare expected vs live schema and repair each drift
- Webhook: send a dbt / PostgreSQL error to the failure webhook
- History: every run in this browser session

Launch via CLI:
    python main.py --dashboard
or directly:
    streamlit run dashboard/app.py

Project ID: F26-176-DriftOps
Module: dashboard/app.py
"""

from datetime import datetime
from pathlib import Path
import re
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



# ------------------------------------------------------------------------------
# Additional Class 1-5 cases across the orders, products and payments tables.
# Merged into SCENARIOS below, grouped by class (original case first).
# ------------------------------------------------------------------------------

def _mock_pass(model_name: str, total: int, note: str) -> Dict[str, Any]:
    """Simulated sandbox result: every dbt test on the model passes."""
    return {
        "f_tests": 0.0,
        "total": total,
        "passed": total,
        "failed": 0,
        "port": 5433,
        "logs": [f"PASS: {total} of {total} dbt tests on {model_name} succeeded. {note}"],
    }


def _scenario(
    class_id: str,
    failure_class: str,
    model_name: str,
    broken_sql: str,
    payload: Dict[str, Any],
    description: str,
    note: str,
    old_column: Optional[str] = None,
    new_column: Optional[str] = None,
    source_type: str = "VARCHAR",
    target_type: str = "VARCHAR",
    tests_total: int = 2,
) -> Dict[str, Any]:
    return {
        "class_id": class_id,
        "failure_class": failure_class,
        "model_name": model_name,
        "old_column": old_column,
        "new_column": new_column,
        "source_type": source_type,
        "target_type": target_type,
        "broken_sql": broken_sql,
        "payload": payload,
        "mock_sandbox_result": _mock_pass(model_name, tests_total, note),
        "description": description,
    }


EXTRA_SCENARIOS: Dict[str, Dict[str, Any]] = {
    # ---------------- Class 1: Column Rename ----------------
    "Class 1: Column Rename (order_total -> order_total_amount)": _scenario(
        "Class 1", "column_rename", "stg_orders",
        "SELECT\n    order_id,\n    customer_id,\n    order_date,\n    order_total\nFROM raw.raw_orders",
        {"old_col": "order_total", "new_col": "order_total_amount"},
        "Orders table renamed 'order_total' to 'order_total_amount'. The names are very close, so confidence is high.",
        "order_total_amount AS order_total keeps the model's output unchanged.",
        old_column="order_total", new_column="order_total_amount",
        source_type="NUMERIC", target_type="NUMERIC",
    ),
    "Class 1: Column Rename (product_name -> title)": _scenario(
        "Class 1", "column_rename", "stg_products",
        "SELECT\n    product_id,\n    product_name,\n    category,\n    unit_price\nFROM raw.raw_products",
        {"old_col": "product_name", "new_col": "title"},
        "Products table renamed 'product_name' to 'title'. The names share almost nothing, so confidence falls below the safety floor and the change is blocked.",
        "title AS product_name compiles, but the rename guess is too weak to trust.",
        old_column="product_name", new_column="title",
    ),
    # ---------------- Class 2: Type Shift ----------------
    "Class 2C: Type Shift — Upstream TIMESTAMPTZ -> TIMESTAMP (lossless restore)": _scenario(
        "Class 2C", "type_shift", "stg_payments",
        "SELECT\n    payment_id,\n    order_id,\n    amount,\n    paid_at\nFROM raw.raw_payments",
        {"column_name": "paid_at", "baseline_type": "TIMESTAMPTZ", "live_type": "TIMESTAMP"},
        "Payments 'paid_at' lost its time zone upstream (TIMESTAMPTZ -> TIMESTAMP). Casting back to TIMESTAMPTZ is lossless.",
        "CAST(paid_at AS TIMESTAMPTZ) restores the contract.",
        source_type="TIMESTAMPTZ", target_type="TIMESTAMP",
    ),
    "Class 2D: Type Shift — Upstream INTEGER -> VARCHAR (restore needs review)": _scenario(
        "Class 2D", "type_shift", "stg_products",
        "SELECT\n    product_id,\n    sku,\n    stock_qty\nFROM raw.raw_products",
        {"column_name": "stock_qty", "baseline_type": "INTEGER", "live_type": "VARCHAR"},
        "Products 'stock_qty' now arrives as text (INTEGER -> VARCHAR). Casting text back to INTEGER can fail on bad values, so a person should review it.",
        "CAST(stock_qty AS INT) restores the INTEGER contract on today's data.",
        source_type="INTEGER", target_type="VARCHAR",
    ),
    # ---------------- Class 3: Column Drop / Add ----------------
    "Class 3: Dropped Column (orders.legacy_notes)": _scenario(
        "Class 3", "column_drop_add", "stg_orders",
        "SELECT\n    order_id,\n    status,\n    quantity,\n    legacy_notes\nFROM raw.raw_orders",
        {"dropped_columns": ["legacy_notes"], "added_columns": []},
        "Orders table dropped 'legacy_notes'. A NULL placeholder keeps the model's columns stable; dropping data always needs review.",
        "NULL AS legacy_notes keeps the downstream column list intact.",
    ),
    "Class 3: Added Column (products.weight_grams)": _scenario(
        "Class 3", "column_drop_add", "stg_products",
        "SELECT\n    product_id,\n    product_name,\n    unit_price\nFROM raw.raw_products",
        {"dropped_columns": [], "added_columns": ["weight_grams"]},
        "Products table gained a new 'weight_grams' column. Adding it changes no existing column, but every Class 3 change goes to a person for review.",
        "weight_grams appended to the SELECT list.",
    ),
    # ---------------- Class 4: Nullability ----------------
    "Class 4: Nullability Loosened (payments.payment_method, no default)": _scenario(
        "Class 4", "nullability", "stg_payments",
        "SELECT\n    payment_id,\n    order_id,\n    payment_method,\n    amount\nFROM raw.raw_payments",
        {"column_name": "payment_method"},
        "Payments 'payment_method' can now be NULL. No safe default exists, so DriftOps opens an issue for an engineer instead of guessing.",
        "Sandbox skipped: no automated patch for nullability without a default.",
    ),
    "Class 4: Nullability Loosened (orders.status, engineer default 'UNKNOWN')": _scenario(
        "Class 4", "nullability", "stg_orders",
        "SELECT\n    order_id,\n    customer_id,\n    status\nFROM raw.raw_orders",
        {"column_name": "status", "default_value": "'UNKNOWN'"},
        "Orders 'status' can now be NULL and an engineer has chosen 'UNKNOWN' as the default, so DriftOps writes the COALESCE patch and sends it for review.",
        "COALESCE(status, 'UNKNOWN') keeps the column non-null.",
    ),
    # ---------------- Class 5: Table Rename ----------------
    "Class 5: Table Rename (raw.raw_orders -> raw.orders_v2)": _scenario(
        "Class 5", "model_rename", "stg_orders",
        "SELECT\n    order_id,\n    customer_id,\n    order_total\nFROM raw.raw_orders",
        {"old_model_name": "raw.raw_orders", "new_model_name": "raw.orders_v2",
         "old_table_name": "raw_orders", "new_table_name": "orders_v2"},
        "Orders source table renamed to raw.orders_v2. Only the FROM target changes.",
        "FROM raw.orders_v2 resolves cleanly.",
    ),
    "Class 5: Table Rename (raw.raw_payments -> raw.payment_transactions)": _scenario(
        "Class 5", "model_rename", "stg_payments",
        "SELECT\n    payment_id,\n    order_id,\n    amount\nFROM raw.raw_payments",
        {"old_model_name": "raw.raw_payments", "new_model_name": "raw.payment_transactions",
         "old_table_name": "raw_payments", "new_table_name": "payment_transactions"},
        "Payments source table renamed to raw.payment_transactions. Only the FROM target changes; the columns are the same.",
        "FROM raw.payment_transactions resolves cleanly.",
    ),
}


def _class_number(cfg: Dict[str, Any]) -> int:
    match = re.search(r"\d", cfg.get("class_id", ""))
    return int(match.group()) if match else 99


# Group by class number; within a class the original case stays first.
SCENARIOS = dict(
    sorted({**SCENARIOS, **EXTRA_SCENARIOS}.items(), key=lambda item: _class_number(item[1]))
)

CLASS_LABELS: Dict[int, str] = {
    1: "Class 1 · Column rename",
    2: "Class 2 · Type shift",
    3: "Class 3 · Column dropped / added",
    4: "Class 4 · Nullability change",
    5: "Class 5 · Table rename",
    6: "Class 6 · Business logic change",
    7: "Class 7 · Duplicate rows (grain)",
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
    "Product Catalogue: Column Rename + Type Shift (raw.raw_products)": {
        "description": "Class 1 rename (product_name -> product_name_full) and Class 2 type shift (stock_qty: integer -> varchar) on the products table.",
        "baseline": {
            "raw.raw_products": TableSchema(
                table_name="raw.raw_products",
                columns={
                    "product_id": ColumnSchema("product_id", "integer", is_nullable=False),
                    "product_name": ColumnSchema("product_name", "varchar", is_nullable=False),
                    "unit_price": ColumnSchema("unit_price", "numeric", is_nullable=False),
                    "stock_qty": ColumnSchema("stock_qty", "integer", is_nullable=False),
                },
            )
        },
        "live": {
            "raw.raw_products": TableSchema(
                table_name="raw.raw_products",
                columns={
                    "product_id": ColumnSchema("product_id", "integer", is_nullable=False),
                    "product_name_full": ColumnSchema("product_name_full", "varchar", is_nullable=False),
                    "unit_price": ColumnSchema("unit_price", "numeric", is_nullable=False),
                    "stock_qty": ColumnSchema("stock_qty", "varchar", is_nullable=False),
                },
            )
        },
        "model_sql_map": {
            "stg_products": "SELECT product_id, product_name, unit_price, stock_qty FROM raw.raw_products"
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
    "Class 1: Qualified Rename HINT (orders.order_total)": {
        "model_name": "stg_orders",
        "failed_sql": "SELECT order_id, order_total FROM raw.raw_orders",
        "error_message": (
            'ERROR: column "order_total" does not exist\n'
            'HINT:  Perhaps you meant to reference the column "raw_orders.order_total_amount".'
        ),
    },
    "Class 4: NOT NULL Violation (payments.payment_method)": {
        "model_name": "stg_payments",
        "failed_sql": "SELECT payment_id, payment_method, amount FROM raw.raw_payments",
        "error_message": 'ERROR: null value in column "payment_method" of relation "stg_payments" violates not-null constraint',
    },
    "Class 5: Missing Source Table (raw.raw_payments, no replacement)": {
        "model_name": "stg_payments",
        "failed_sql": "SELECT payment_id, order_id, amount FROM raw.raw_payments",
        "error_message": 'ERROR: relation "raw.raw_payments" does not exist',
    },
}


# ==============================================================================
# Modular Business Logic Helpers (Test-Safe / Streamlit-Independent)
# ==============================================================================

def get_scenario_names() -> List[str]:
    """Return ordered list of all pre-configured DriftOps demo scenarios."""
    return list(SCENARIOS.keys())


def get_scenario_classes() -> List[str]:
    """Return the drift-class labels that have at least one scenario, in class order."""
    numbers = sorted({_class_number(cfg) for cfg in SCENARIOS.values()})
    return [CLASS_LABELS.get(n, f"Class {n}") for n in numbers]


def get_scenarios_for_class(class_label: str) -> List[str]:
    """Return scenario names belonging to a class label from get_scenario_classes()."""
    match = re.search(r"\d", class_label)
    number = int(match.group()) if match else -1
    return [name for name, cfg in SCENARIOS.items() if _class_number(cfg) == number]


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
            f"✅ **Tier 1 · Auto-fix.** The `{failure_class}` repair passed every check and was applied.",
        )
    if tier == "TIER_2_ASSIST":
        return (
            "warning",
            f"👀 **Tier 2 · Needs review.** The `{failure_class}` repair passed its tests, but a person should approve it.",
        )
    return (
        "error",
        f"⛔ **Tier 3 · Blocked.** The `{failure_class}` change is not safe to repair automatically.",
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
#
# Layout follows common HCI guidance:
#   * Visual hierarchy  - every result opens with ONE decision card.
#   * Progressive disclosure - details (gates, risk maths, diff, logs) sit in
#     collapsed expanders; only the SQL change is shown by default.
#   * Consistency - all three modes render results through _render_result().
#   * Recognition over recall - plain tier names first, symbols second.
#   * Redundant coding - colour is always paired with an icon and text.
# ==============================================================================

TIER_META: Dict[str, Dict[str, str]] = {
    "TIER_1_AUTO_FIX": {
        "label": "Auto-fix",
        "icon": "✅",
        "level": "success",
        "short": "Tier 1",
    },
    "TIER_2_ASSIST": {
        "label": "Needs review",
        "icon": "👀",
        "level": "warning",
        "short": "Tier 2",
    },
    "TIER_3_FALLBACK": {
        "label": "Blocked",
        "icon": "⛔",
        "level": "error",
        "short": "Tier 3",
    },
}

ACTION_LABELS: Dict[str, str] = {
    "PR_AUTO_MERGED": "Patch merged to staging",
    "PR_ASSIST_OPENED": "Pull request opened for review",
    "ISSUE_ASSIST_REQUESTED": "Issue opened for an engineer",
    "ISSUE_ESCALATED": "Issue escalated to the data team",
}

GATE_LABELS = (
    "All sandbox tests pass",
    "Repair confidence is high enough",
    "Repair keeps the query's logic intact",
)


def _tier_meta(tier: str) -> Dict[str, str]:
    """Return display metadata (label, icon, banner level) for a Decision Tier."""
    return TIER_META.get(tier, TIER_META["TIER_3_FALLBACK"])


def _action_label(action_type: str) -> str:
    return ACTION_LABELS.get(action_type, action_type or "No action")


def _pretty_sql(sql: str) -> str:
    """Format SQL over several lines for display only; returns the input if it cannot be parsed."""
    if not sql or "\n" in sql.strip():
        return sql
    try:
        import sqlglot

        return sqlglot.transpile(sql, read="postgres", write="postgres", pretty=True)[0]
    except Exception:
        return sql


def _render_result(
    st: Any,
    res: Dict[str, Any],
    *,
    failure_class: str,
    risk_score: Optional[float] = None,
    n_downstream: int = 1,
    show_details: bool = True,
) -> None:
    """Render one pipeline result consistently: decision card, 3 metrics, SQL, details."""
    tier = str(res.get("tier", "TIER_3_FALLBACK"))
    remediation = res.get("remediation") or {}
    git_patch = res.get("git_patch") or {}
    action_type = str(remediation.get("action_type", ""))

    c_ast = float(res.get("c_ast", 0.0))
    risk = float(res.get("risk_score", 1.0) if risk_score is None else risk_score)
    passed = int(res.get("tests_passed", 0))
    total = int(res.get("tests_total", 0))
    settings = get_settings()

    # 1. Decision card: the answer first.
    level, message = format_tier_banner(tier, failure_class)
    getattr(st, level)(f"{message}  \n**Next step:** {_action_label(action_type)}.")

    # 2. Three key numbers, explained on hover rather than in captions.
    m1, m2, m3 = st.columns(3)
    m1.metric(
        "Confidence (C_AST)",
        f"{c_ast:.2f}",
        help=(
            f"How sure the AST repair is (0-1). Must be at least "
            f"{settings.HARD_GATE_C_AST_FLOOR:.2f} to pass the safety gate."
        ),
    )
    m2.metric(
        "Risk (R)",
        f"{risk:.2f}",
        help=(
            f"Deployment risk (0-1). Auto-fix below {settings.TIER_1_MAX_RISK:.2f}, "
            f"review below {settings.TIER_2_MAX_RISK:.2f}, blocked above."
        ),
    )
    m3.metric(
        "Sandbox tests",
        f"{passed} / {total}" if total else "—",
        help="dbt tests run against the patch in an isolated PostgreSQL sandbox. All must pass.",
    )

    # 3. What changed.
    patched_sql = _pretty_sql(res.get("patched_sql", ""))
    broken_sql = _pretty_sql(res.get("broken_sql", ""))
    if broken_sql:
        left, right = st.columns(2)
        with left:
            st.caption("Before (broken)")
            st.code(broken_sql, language="sql")
        with right:
            st.caption("After (repaired)")
            st.code(patched_sql or "-- no patch generated", language="sql")
    elif patched_sql:
        st.caption("Repaired SQL")
        st.code(patched_sql, language="sql")

    if not show_details:
        return

    # 4. Details on demand.
    with st.expander("Why this decision?"):
        st.markdown("**Safety gates** (all must pass)")
        gate_rows = build_hard_gates_table(res, c_ast_floor=settings.HARD_GATE_C_AST_FLOOR)
        for label, row in zip(GATE_LABELS, gate_rows):
            mark = "✅ Pass" if row["Gate Status"] == "PASS" else "❌ Fail"
            st.markdown(
                f"{mark} · {label} — observed **{row['Observed Value']}** "
                f"(needs {row['Required Threshold']})"
            )

        if res.get("hard_gates_passed"):
            breakdown = explain_risk_breakdown(
                d_impact=float(res.get("d_impact", 0.0)),
                c_ast=c_ast,
                t_compat=float(res.get("t_compat", 1.0)),
                c_ast_floor=settings.HARD_GATE_C_AST_FLOOR,
                w_d_impact=settings.RISK_WEIGHT_D_IMPACT,
                w_u_ast=settings.RISK_WEIGHT_U_AST,
                w_t_risk=settings.RISK_WEIGHT_T_RISK,
            )
            st.markdown("**Risk breakdown**  `R = 0.4·D_impact + 0.4·U_ast + 0.2·T_risk`")
            parts = [
                ("Blast radius", "d_impact", f"{n_downstream} downstream model(s)"),
                ("Uncertainty", "u_ast", "from confidence"),
                ("Type-cast risk", "t_risk", "from type compatibility"),
            ]
            for label, key, hint in parts:
                value = float(breakdown[key])
                contrib = float(breakdown["contributions"][key])
                st.progress(min(1.0, value), text=f"{label}: {value:.2f} ({hint}) → adds {contrib:.2f} to R")
        else:
            st.markdown("A safety gate failed, so the risk score is not used: the change is blocked.")

        reasons = res.get("reasons") or []
        if reasons:
            st.markdown("**Notes**")
            for reason in reasons:
                st.markdown(f"- {reason}")

    if git_patch.get("unified_diff") or remediation:
        with st.expander("Git diff & pull request"):
            if git_patch.get("unified_diff"):
                st.caption(
                    f"File `{git_patch.get('target_file', '')}` on branch `{git_patch.get('branch_name', '')}`"
                )
                st.code(git_patch["unified_diff"], language="diff")
            if remediation:
                url = remediation.get("html_url", "")
                if url:
                    st.markdown(f"**Dry-run link:** [{url}]({url})")
                body = remediation.get("body_markdown", "")
                if body:
                    st.markdown(body)

    logs = res.get("logs") or []
    if logs:
        with st.expander("Sandbox logs"):
            st.code("\n".join(str(x) for x in logs), language="text")


def _log_run(st: Any, **entry: Any) -> None:
    st.session_state["audit_history"].append(create_audit_entry(**entry))


def _render_single_drift_tab(
    st: Any,
    use_mock_sandbox: bool,
    n_downstream: int,
) -> None:
    """Render the Repair tab: pick a drift scenario, run, read the decision."""
    with st.container(border=True):
        col_class, col_case = st.columns([2, 3])
        selected_class = col_class.selectbox(
            "Drift class",
            options=get_scenario_classes(),
            index=0,
            key="tab1_class_select",
            help="The 7 kinds of schema drift DriftOps recognises.",
        )
        class_cases = get_scenarios_for_class(selected_class)
        selected_scenario = col_case.selectbox(
            f"Case ({len(class_cases)} available)",
            options=class_cases,
            index=0,
            key=f"tab1_scenario_select_{selected_class}",
            format_func=lambda name: name.split(": ", 1)[-1],
        )
        scenario_cfg = get_scenario_config(selected_scenario)
        st.caption(scenario_cfg["description"])

        with st.expander("Edit model SQL (optional)"):
            custom_sql = st.text_area(
                "Model SQL",
                value=scenario_cfg["broken_sql"],
                height=150,
                key=f"sql_editor_{selected_scenario}",
                label_visibility="collapsed",
            )
        run_clicked = st.button("Run repair", type="primary", key="tab1_run_button")

    with st.spinner("Repairing, testing in the sandbox and scoring risk..."):
        res = execute_dashboard_pipeline(
            scenario_name=selected_scenario,
            custom_sql=custom_sql,
            n_downstream=n_downstream,
            use_mock_sandbox=use_mock_sandbox,
        )

    tier = res.get("tier", "TIER_3_FALLBACK")
    failure_class = res.get("failure_class", scenario_cfg["failure_class"])

    last_key = f"{selected_scenario}:{n_downstream}:{use_mock_sandbox}"
    if run_clicked or st.session_state.get("last_tab1_run") != last_key:
        st.session_state["last_tab1_run"] = last_key
        _log_run(
            st,
            source_mode="Repair",
            model_name=scenario_cfg["model_name"],
            failure_class=failure_class,
            c_ast=float(res.get("c_ast", 0.0)),
            risk_score=float(res.get("risk_score", 1.0)),
            tier=tier,
            action_type=(res.get("remediation") or {}).get("action_type", "N/A"),
        )
        if run_clicked:
            st.toast("Repair finished.", icon="✅")

    st.subheader("Result")
    _render_result(st, res, failure_class=failure_class, n_downstream=n_downstream)


def _render_preflight_tab(
    st: Any,
    use_mock_sandbox: bool,
    n_downstream: int,
) -> None:
    """Render the Pre-flight tab: compare expected vs live schema before dbt runs."""
    with st.container(border=True):
        selected_preset = st.selectbox(
            "Warehouse snapshot",
            options=get_preflight_preset_names(),
            index=0,
            key="tab2_preflight_preset",
        )
        preset_cfg = PREFLIGHT_PRESETS[selected_preset]
        st.caption(preset_cfg["description"])

        with st.expander("View expected vs live schema"):
            col_base, col_live = st.columns(2)
            with col_base:
                st.caption("Expected (dbt contract)")
                st.dataframe(schema_to_display_rows(preset_cfg["baseline"]), hide_index=True)
            with col_live:
                st.caption("Live (warehouse)")
                st.dataframe(schema_to_display_rows(preset_cfg["live"]), hide_index=True)

        scan_clicked = st.button("Scan for drift", type="primary", key="tab2_scan_button")

    if scan_clicked:
        with st.spinner("Comparing schemas and repairing each drift..."):
            scan_result = execute_preflight_scan(
                preset_name=selected_preset,
                n_downstream=n_downstream,
                use_mock_sandbox=use_mock_sandbox,
            )
        st.session_state["last_preflight_result"] = scan_result
        for report in scan_result["reports"]:
            p_res = report.get("pipeline_result") or {}
            _log_run(
                st,
                source_mode="Pre-flight",
                model_name=report.get("model_name", "stg_model"),
                failure_class=report.get("failure_class", "unknown"),
                c_ast=float(p_res.get("c_ast", report.get("confidence", 0.0))),
                risk_score=float(report.get("risk_score", 1.0)),
                tier=str(report.get("tier", "TIER_3_FALLBACK")),
                action_type=str((p_res.get("remediation") or {}).get("action_type", "N/A")),
            )
        st.toast(f"Found {len(scan_result['reports'])} drift(s).", icon="🔍")

    scan_out = st.session_state.get("last_preflight_result")
    if not scan_out or scan_out.get("preset_name") != selected_preset:
        st.info("Choose a snapshot and press **Scan for drift** to check it.")
        return

    reports = scan_out["reports"]
    if not reports:
        st.success("No drift found: the live schema matches the contract.")
        return

    counts = {key: 0 for key in TIER_META}
    for report in reports:
        key = str(report.get("tier", "TIER_3_FALLBACK"))
        counts[key] = counts.get(key, 0) + 1
    summary = ", ".join(
        f"{counts[key]} {meta['label'].lower()}" for key, meta in TIER_META.items() if counts.get(key)
    )
    st.subheader(f"{len(reports)} drift(s) found")
    st.caption(summary)

    for idx, report in enumerate(reports, 1):
        p_res = dict(report.get("pipeline_result") or {})
        p_res.setdefault("patched_sql", report.get("patched_sql", ""))
        p_res.setdefault("tier", report.get("tier", "TIER_3_FALLBACK"))
        meta = _tier_meta(str(p_res["tier"]))
        f_class = report.get("failure_class", "")
        label = f"{meta['icon']} Drift {idx} · {f_class} on {report.get('table_name')} · {meta['label']}"
        with st.expander(label, expanded=(idx == 1)):
            _render_result(
                st,
                p_res,
                failure_class=f_class,
                risk_score=float(report.get("risk_score", p_res.get("risk_score", 1.0))),
                n_downstream=n_downstream,
                show_details=False,
            )


def _render_webhook_tab(
    st: Any,
    use_mock_sandbox: bool,
    n_downstream: int,
) -> None:
    """Render the Webhook tab: paste a failed dbt run's error and let DriftOps react."""
    selected_preset = st.selectbox(
        "Example failure",
        options=get_webhook_preset_names(),
        index=0,
        key="tab3_webhook_preset",
    )
    preset = WEBHOOK_PRESETS[selected_preset]

    with st.form(key=f"wh_form_{selected_preset}", border=True):
        col_m, col_s = st.columns([1, 2])
        model_name = col_m.text_input("dbt model", value=preset["model_name"])
        failed_sql = col_s.text_input("Failing SQL", value=preset["failed_sql"])
        error_msg = st.text_area(
            "Error log",
            value=preset["error_message"],
            height=110,
            help="The PostgreSQL / dbt error, as sent to POST /api/v1/webhook/failure.",
        )
        submitted = st.form_submit_button("Send webhook", type="primary")

    if submitted:
        with st.spinner("Classifying the error and repairing..."):
            resp = execute_webhook_simulation(
                error_message=error_msg,
                model_name=model_name,
                failed_sql=failed_sql,
                downstream_count=n_downstream,
                use_mock_sandbox=use_mock_sandbox,
            )
        st.session_state["last_webhook_response"] = resp
        summary = resp.get("decision_summary") or {}
        _log_run(
            st,
            source_mode="Webhook",
            model_name=model_name,
            failure_class=resp.get("detected_class", "unknown_drift"),
            c_ast=float(summary.get("c_ast", 0.0)),
            risk_score=float(summary.get("risk_score", 1.0)),
            tier=str(summary.get("tier", "TIER_3_FALLBACK")),
            action_type=str((summary.get("remediation") or {}).get("action_type", "N/A")),
        )
        st.toast(f"Classified as {resp.get('detected_class')}.", icon="⚡")

    wh_resp = st.session_state.get("last_webhook_response")
    if not wh_resp:
        st.info("Pick an example failure (or edit it) and press **Send webhook**.")
        return

    summary = dict(wh_resp.get("decision_summary") or {})
    detected_class = wh_resp.get("detected_class", "unknown_drift")
    st.subheader("Result")
    st.caption(f"Detected drift class: **{detected_class}**")
    _render_result(st, summary, failure_class=detected_class, n_downstream=n_downstream)
    with st.expander("Details extracted from the error"):
        st.json(wh_resp.get("extracted_payload", {}))


def _render_history_tab(st: Any) -> None:
    """Render the History tab: every run in this browser session."""
    history = st.session_state.get("audit_history", [])
    if not history:
        st.info("No runs yet. Results from the other tabs appear here.")
        return

    head_left, head_right = st.columns([4, 1])
    head_left.caption(f"{len(history)} run(s) this session, newest first.")
    if head_right.button("Clear history", key="clear_audit_log"):
        st.session_state["audit_history"] = []
        st.rerun()
    rows = []
    for entry in reversed(history):
        meta = _tier_meta(str(entry.get("Tier", "")))
        rows.append({
            "Time": entry.get("Timestamp"),
            "Source": entry.get("Source Mode"),
            "Model": entry.get("Model"),
            "Drift class": entry.get("Drift Class"),
            "Decision": f"{meta['icon']} {meta['short']} · {meta['label']}",
            "Confidence": entry.get("C_AST"),
            "Risk": entry.get("Risk Score (R)"),
            "Action": _action_label(str(entry.get("GitOps Action", ""))),
        })
    st.dataframe(
        rows,
        width="stretch",
        hide_index=True,
        column_config={
            "Confidence": st.column_config.NumberColumn(format="%.2f"),
            "Risk": st.column_config.NumberColumn(format="%.2f"),
        },
    )


def render_dashboard() -> None:
    """Render the DriftOps Streamlit dashboard."""
    import streamlit as st

    st.set_page_config(
        page_title="DriftOps",
        page_icon="🛡️",
        layout="wide",
    )
    st.session_state.setdefault("audit_history", [])

    st.markdown(
        """
        <style>
        .block-container { padding-top: 2rem; max-width: 1200px; }
        div[data-testid="stMetric"] {
            border: 1px solid rgba(148, 163, 184, 0.3);
            border-radius: 8px;
            padding: 10px 14px;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    with st.sidebar:
        st.header("Settings")
        live_docker = st.toggle(
            "Use live Docker sandbox",
            value=False,
            help="Off: fast simulated tests. On: starts a real PostgreSQL 15 container (slower, needs Docker).",
        )
        use_mock_sandbox = not live_docker
        n_downstream = st.slider(
            "Downstream models affected",
            min_value=1,
            max_value=10,
            value=1,
            help="How many dbt models depend on the changed one. More models means a bigger blast radius and higher risk.",
        )
        st.caption("These settings apply to every tab.")

        with st.expander("About DriftOps"):
            st.markdown(
                "1. **Detect:** pre-flight schema diff or a failure webhook\n"
                "2. **Repair:** AST rewrite with sqlglot\n"
                "3. **Verify:** dbt tests in a PostgreSQL sandbox\n"
                "4. **Decide:** safety gates, risk score, tier\n\n"
                "Project F26-176"
            )

    st.title("🛡️ DriftOps")
    st.caption("Detects schema drift, repairs the dbt SQL, tests it safely, and decides whether to ship it.")

    tab_repair, tab_preflight, tab_webhook, tab_history = st.tabs(
        ["Repair", "Pre-flight scan", "Webhook", "History"]
    )
    with tab_repair:
        _render_single_drift_tab(st, use_mock_sandbox=use_mock_sandbox, n_downstream=n_downstream)
    with tab_preflight:
        _render_preflight_tab(st, use_mock_sandbox=use_mock_sandbox, n_downstream=n_downstream)
    with tab_webhook:
        _render_webhook_tab(st, use_mock_sandbox=use_mock_sandbox, n_downstream=n_downstream)
    with tab_history:
        _render_history_tab(st)


if __name__ == "__main__":
    render_dashboard()
