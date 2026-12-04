# DriftOps CI/CD Automation & Quality Assurance Pipeline

**Project ID:** `F26-176-DriftOps`  
**Target Environment:** Python 3.11 | Ubuntu Latest | GitHub Actions

---

## 1. Overview & Purpose

The **DriftOps Continuous Integration (CI) Pipeline** guarantees deterministic reliability across all subsystems: Dual-Mode Detection, AST Patch Synthesis, Ephemeral Docker Sandbox verification, 3-Tier Risk Gating, Git/GitHub Remediation, and the Streamlit Dashboard.

The workflow is defined in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) and triggers automatically on:
- Every push to `main`.
- Every pull request targeting `main`.
- Manual invocation via `workflow_dispatch`.

---

## 2. Pipeline Steps

1. **Python Setup & Dependency Caching**: Provisions Python `3.11` on `ubuntu-latest` with pip caching keyed by `requirements.txt`.
2. **Git Identity Configuration**: Configures global Git user metadata (`DriftOps CI`) so isolated temporary Git branch/commit tests in `tests/test_git_ops.py` run cleanly on fresh runners.
3. **Dependency Installation**: Installs all runtime and testing dependencies from `requirements.txt`.
4. **Step 1 — Full Unit & Integration Test Suite**: Executes `pytest -v --tb=short` covering AST parsing, 7-Class taxonomy repair, safety gates, pre-flight diffing, FastAPI webhook parsing, Git/GitHub remediation, and Streamlit dashboard smoke checks.
5. **Step 2 — End-to-End CLI Smoke Verification**: Exercises `main.py --demo-all --mock-sandbox`, `--demo-preflight --mock-sandbox`, and `--demo-webhook --mock-sandbox`.
6. **Step 3 — Dashboard Import & Syntax Sanity Check**: Compiles all Python packages (`compileall`) and verifies `import dashboard.app` loads cleanly.

---

## 3. Local Verification

```bash
pip install -r requirements.txt
pytest -v --tb=short
python main.py --demo-all --mock-sandbox
python main.py --demo-preflight --mock-sandbox
python main.py --demo-webhook --mock-sandbox
python -c "import dashboard.app; print('Dashboard loaded successfully')"
```

---

## 4. Runner Notes & Troubleshooting

- **Mock Sandbox Flag (`--mock-sandbox`)**: GitHub-hosted `ubuntu-latest` runners execute CLI smoke checks without requiring an external Docker Compose database stack; `--mock-sandbox` exercises the full orchestrator and risk gate pipeline deterministically.
- **Temporary Git Identity**: `tests/test_git_ops.py` creates isolated local commits; ensure `git config user.name` and `git config user.email` are set before running locally.
- **Targeted Risk Gate Verification**: Run `pytest tests/test_gate.py -v` to validate UC-08 hard gates, normalized risk formulas, and tier routing policies in isolation.
