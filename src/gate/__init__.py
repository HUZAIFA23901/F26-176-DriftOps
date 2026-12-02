"""Gate Module: Verification, AST structural floor checks, and risk scoring.

Responsible for:
- Enforcing Hard Gate AST floor (HARD_GATE_C_AST_FLOOR)
- Multi-tier risk policy evaluation (Tier 1 autonomous vs Tier 2 bounded candidate)
- Deterministic verification before applying any automated dbt fixes
"""

from src.gate.hard_gates import (
    MANDATORY_OVERRIDE_CLASSES,
    evaluate_hard_gates,
    check_class_override,
)
from src.gate.risk_calculator import (
    DEFAULT_C_AST_FLOOR,
    DEFAULT_N_SAT,
    DEFAULT_W_D_IMPACT,
    DEFAULT_W_U_AST,
    DEFAULT_W_T_RISK,
    calculate_d_impact,
    calculate_u_ast,
    calculate_t_risk,
    calculate_risk_score,
    explain_risk_breakdown,
)
from src.gate.decision_engine import ExecutionTier, DecisionResult, evaluate_patch_tier

__all__ = [
    "MANDATORY_OVERRIDE_CLASSES",
    "evaluate_hard_gates",
    "check_class_override",
    "DEFAULT_C_AST_FLOOR",
    "DEFAULT_N_SAT",
    "DEFAULT_W_D_IMPACT",
    "DEFAULT_W_U_AST",
    "DEFAULT_W_T_RISK",
    "calculate_d_impact",
    "calculate_u_ast",
    "calculate_t_risk",
    "calculate_risk_score",
    "explain_risk_breakdown",
    "ExecutionTier",
    "DecisionResult",
    "evaluate_patch_tier",
]
