# DriftOps: Autonomous Schema Drift Repair & Verification Gate

[![DriftOps CI Pipeline](https://github.com/HUZAIFA23901/F26-176-DriftOps/actions/workflows/ci.yml/badge.svg)](https://github.com/HUZAIFA23901/F26-176-DriftOps/actions/workflows/ci.yml)

**Project ID:** `F26-176-DriftOps`  
**Stack:** Python 3.10 / 3.11 | `sqlglot` | `dbt-core` 1.7+ | PostgreSQL 15 | Docker | FastAPI | Streamlit

---

## 1. Project Overview

**DriftOps** is an autonomous schema drift repair and verification gate built for modern `dbt-core` analytics engineering workflows. When upstream operational databases evolve (column renames, type shifts, dropped fields, nullability changes, or table migrations), downstream dbt models fail silently or crash in production.

DriftOps automates detection, AST-level SQL synthesis, shadow container verification, deterministic risk gating, and Git/GitHub remediation through a zero-trust 4-stage pipeline.

---

## 2. 4-Stage Architecture

```mermaid
flowchart LR
    A[Stage 1: Dual-Mode Detection<br/>Preflight Diff + FastAPI Webhook] --> B[Stage 2: AST Repair & Confidence<br/>sqlglot + C_AST Scoring]
    B --> C[Stage 3: Docker Shadow Sandbox<br/>PostgreSQL 15 + dbt test]
    C --> D[Stage 4: Safety Gates & GitOps<br/>Tier 1 / 2 / 3 Routing + PR / Issue]
```

1. **Stage 1 — Dual-Mode Drift Detection (`src/detector/`)**:
   - **Proactive Pre-flight (`preflight.py`)**: Compares live PostgreSQL `information_schema` metadata against stored baseline manifests before dbt runs.
   - **Reactive Webhook (`webhook_server.py`)**: FastAPI `/api/v1/webhook/failure` endpoint ingesting dbt/PostgreSQL runtime errors and mapping them into the 7-Class Taxonomy. Every request must carry the shared secret in the `X-DriftOps-Secret` header (`DRIFTOPS_WEBHOOK_SECRET`); with no secret configured the endpoint refuses all requests. Sandbox results can never be supplied by the caller.
2. **Stage 2 — AST SQL Repair & Confidence Scoring (`src/compiler/`)**:
   - Uses `sqlglot` (`ast_parser.py` + `synthesizer.py`) to rewrite SQL projections cleanly while enforcing structural safety rules (`rules.py`).
   - Computes structural confidence: $C_{\text{AST}} = 0.4 \cdot S_{\text{name}} + 0.4 \cdot T_{\text{compat}} + 0.2 \cdot I_{\text{catalog}}$.
   - Class 1 ambiguity penalty: if the runner-up rename candidate's name similarity is within 0.05 of the best one, the rename confidence and $C_{\text{AST}}$ are multiplied by 0.85 and the reason `ambiguous rename candidates` is recorded.
3. **Stage 3 — Ephemeral Docker Sandbox (`src/sandbox/`)**:
   - Provisions temporary isolated `postgres:15-alpine` containers via the Docker SDK (`container_manager.py`), seeds schemas, builds candidate views, and runs `dbt test` (`dbt_runner.py`) to compute test failure ratio $F_{\text{tests}}$. The shadow database is published on `127.0.0.1` only. $F_{\text{tests}}$ fails closed: zero executed tests, a crashed or non-zero dbt run, or skipped tests never count as a pass.
4. **Stage 4 — Safety Gates, Risk Engine & GitOps Remediation (`src/gate/`, `src/remediation/`)**:
   - Validates 3 Hard Gates ($F_{\text{tests}} == 0.0$, $C_{\text{AST}} \ge 0.80$, `ast_rule_valid == True`) and mandatory class overrides first, then routes on the composite risk score $R$ (see below).
   - Dispatches isolated Git branches/commits (`git_ops.py`) and GitHub PRs or escalation issues (`github_client.py`).

### Risk Score (UC-08)

$R$ is only used for patches that already passed the hard gates and have no class override, so each term is normalised over the range such a patch can actually occupy:

$$U_{\text{ast}} = \operatorname{clamp}\left(\frac{1 - C_{\text{AST}}}{1 - C_{\text{AST,floor}}}, 0, 1\right) \qquad D_{\text{impact}} = \min\left(1, \frac{\log_2(1 + N_{\text{downstream}})}{\log_2(1 + N_{\text{sat}})}\right) \qquad T_{\text{risk}} = 1 - T_{\text{compat}}$$

$$R = 0.4 \cdot D_{\text{impact}} + 0.4 \cdot U_{\text{ast}} + 0.2 \cdot T_{\text{risk}}$$

- $U_{\text{ast}}$ rescales the passing confidence range $[0.80, 1]$ onto $[1, 0]$.
- $D_{\text{impact}}$ grows logarithmically and saturates at $N_{\text{sat}} = 10$ downstream models.
- $T_{\text{risk}}$ is 0 for a lossless type, 0.5 for an explicit cast, 1 for an incompatible type.

| Tier | Condition (after hard gates and class overrides) |
| :--- | :--- |
| Tier 1 (Auto-Fix) | $R < 0.30$ |
| Tier 2 (Assist) | $0.30 \le R < 0.70$ |
| Tier 3 (Fallback) | $R \ge 0.70$ |

Examples: $C_{\text{AST}} = 0.97, N = 1, T_{\text{compat}} = 1.0 \Rightarrow R = 0.18$ (Tier 1); $C_{\text{AST}} = 0.97, N = 10 \Rightarrow R = 0.46$ (Tier 2); $C_{\text{AST}} = 0.80, N = 10, T_{\text{compat}} = 0.5 \Rightarrow R = 0.90$ (Tier 3).

The weights (`RISK_WEIGHT_D_IMPACT`, `RISK_WEIGHT_U_AST`, `RISK_WEIGHT_T_RISK`, must sum to 1.0), `D_IMPACT_N_SAT` and the tier thresholds (`TIER_1_MAX_RISK`, `TIER_2_MAX_RISK`, kept in order) are configurable in `src/config.py` / `.env`.

---

## 3. 7-Class Failure Taxonomy & Tier Routing

| Class | Failure Type | Real-World Drift Example | AST Repair Strategy | Routed Execution Tier |
| :--- | :--- | :--- | :--- | :--- |
| **Class 1** | Column Rename | `customer_phone` $\rightarrow$ `contact_number` | Aliases replacement column (`contact_number AS customer_phone`) | **Tier 1 (Auto-Fix)** for a confident match (e.g. `customer_phone_number`, $C_{\text{AST}} \approx 0.97$) / **Tier 2** for a weak or ambiguous match (`contact_number`: $C_{\text{AST}} \approx 0.84$, $R \approx 0.44$) or a high blast radius |
| **Class 2A** | Type Shift, lossless restore | upstream `BIGINT` $\rightarrow$ `INTEGER` | Casts back to the baseline contract type: `CAST(col AS BIGINT)` (lossless) | **Tier 1 (Auto-Fix)** |
| **Class 2B** | Type Shift, lossy restore | upstream `INT` $\rightarrow$ `BIGINT`, or `VARCHAR` $\rightarrow$ `INTEGER` | Casts back to the baseline type (`CAST(col AS INT)` / `AS VARCHAR`); the cast is narrowing or not provably lossless, so human review is mandatory | **Tier 2 (Assist)** |
| **Class 3** | Column Drop / Add | `legacy_fax_number` dropped upstream | Safe `NULL AS legacy_fax_number` contract placeholder | **Tier 2 (Assist)** |
| **Class 4** | Nullability Loosened | `email` changed from `NOT NULL` to `NULLABLE` upstream | No automated default (a generated `COALESCE` would make `not_null` tests pass by construction). An Assist Issue asks an engineer to choose; an engineer-supplied `default_value` is applied as `COALESCE` and still reviewed | **Tier 2 (Assist)** |
| **Class 5** | Model / Table Rename | `raw_customers` $\rightarrow$ `customers_v2` | Rewrites `FROM`/`JOIN` relations & Jinja `ref()` macros | **Tier 1 (Auto-Fix)** |
| **Class 6** | Semantic Shift | Altered `WHERE` clause or formula | Refuses AST mutation to prevent silent logic corruption | **Tier 3 (Fallback)** |
| **Class 7** | Grain / Key Violation | Duplicate primary key rows ($F_{\text{tests}} > 0$) | Hard Gate 1 failure blocks build & escalates via Issue | **Tier 3 (Fallback)** |

---

## 4. Quickstart & Commands

### Setup Environment (Windows PowerShell)
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example -Destination .env
```

### Run Verification Test Suite (`pytest`)
```powershell
pytest -v
# or via CLI:
python main.py --run-tests
```

### Run CLI Demonstrator
```powershell
# Inspect all CLI flags:
python main.py --help

# Run all 7 failure classes sequentially (simulated sandbox + dry-run GitOps):
python main.py --demo-all --mock-sandbox

# Run Proactive Pre-flight & Reactive Webhook demos:
python main.py --demo-preflight --mock-sandbox
python main.py --demo-webhook --mock-sandbox
```

### Launch Interactive Streamlit Dashboard
```powershell
python main.py --dashboard
# or directly:
streamlit run dashboard/app.py
```

---

## 5. Project Structure

```text
driftops-core/
├── main.py                      # Unified CLI orchestrator & dashboard launcher
├── requirements.txt             # Project dependencies
├── dashboard/
│   ├── __init__.py
│   └── app.py                   # Streamlit UI: Repair, Pre-flight scan, Webhook, History tabs
├── src/
│   ├── config.py                # Pydantic settings & risk gate thresholds
│   ├── compiler/                # sqlglot AST parser, C_AST calculator, rules & synthesizer
│   ├── detector/                # Proactive pre-flight diff engine & FastAPI webhook server
│   ├── sandbox/                 # Docker PostgreSQL 15 container manager & dbt test runner
│   ├── gate/                    # Hard safety gates, class overrides, D_impact & tier engine
│   ├── orchestrator/            # End-to-end pipeline & pre-flight runner
│   └── remediation/             # Git branch/diff generator & GitHub PR/Issue REST client
├── testbed/                     # PostgreSQL init SQL & dbt-core verification project
│   ├── init.sql                 # Baseline warehouse: 4 raw tables with seed data
│   └── models/                  # stg_customers, customers, stg_orders, stg_products, stg_payments + tests
└── tests/                       # Comprehensive unit & E2E integration test suite
```

### Test warehouse (`testbed/`)

| Raw table | Rows | Key columns | dbt model(s) |
| :--- | ---: | :--- | :--- |
| `raw.raw_customers` | 10 | `id`, `customer_phone`, `email`, `status`, `loyalty_tier` | `stg_customers` → `customers` |
| `raw.raw_orders` | 12 | `order_id`, `customer_id`, `product_id`, `status`, `amount_cents`, `order_total` | `stg_orders` |
| `raw.raw_products` | 8 | `product_id`, `product_name`, `unit_price`, `sku`, `stock_qty` | `stg_products` |
| `raw.raw_payments` | 12 | `payment_id`, `order_id`, `payment_method`, `amount`, `paid_at` | `stg_payments` |

`init.sql` is the baseline (expected) schema. In live Docker mode the sandbox seeds it, applies the drift under test to the table the model reads from (rename, type change, drop/add, nullability or table rename), deploys the candidate patch and runs that model's dbt tests. The dashboard's Repair tab has 3–4 cases for each of Classes 1–5 across these tables.

---

## 6. Project Contributors

| Name | Role / Area | GitHub / Contact |
| :--- | :--- | :--- |
| **Huzaifa** | Core Pipeline Orchestrator, Decision Engine, Risk Gates | [@HUZAIFA23901](https://github.com/HUZAIFA23901) |
| **Zeeshan Sajid** | AST Parser, SQLGlot Transforms, End-to-End CLI | [@zeeshansajid361](https://github.com/zeeshansajid361) |
| **Adnan** | UC-08 Risk Gate ($C_{\text{AST}}$, $D_{\text{impact}}$, $R$), Execution Tiers & CI/CD | [adnanfreelancer75500@gmail.com](mailto:adnanfreelancer75500@gmail.com) |
