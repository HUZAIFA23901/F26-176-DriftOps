"""Execution Tier Decision Engine for DriftOps (UC-08 Evaluate Risk Gate).

Synthesizes hard gate evaluations, class overrides, DAG blast radius (D_impact),
structural uncertainty (U_ast), type-cast risk (T_risk) and the composite risk
score R = 0.4*D_impact + 0.4*U_ast + 0.2*T_risk to classify candidate repairs
into actionable execution tiers (default thresholds, configurable in Settings):
- Tier 1: Autonomous auto-fix (R < 0.30)
- Tier 2: Bounded PR assist / human review (0.30 <= R < 0.70 or mandatory class override)
- Tier 3: Hard block / manual fallback (R >= 0.70 or failed hard gates)

Hard gates and class overrides are evaluated first and take precedence over R.

Project ID: F26-176-DriftOps
Module: src/gate/decision_engine.py
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional

from src.config import get_settings
from src.gate.hard_gates import evaluate_hard_gates, check_class_override
from src.gate.risk_calculator import (
    calculate_d_impact,
    calculate_risk_score,
    calculate_t_risk,
    calculate_u_ast,
)


class ExecutionTier(str, Enum):
    """Execution tiers for automated patch deployment."""
    TIER_1_AUTO_FIX = "TIER_1_AUTO_FIX"
    TIER_2_ASSIST = "TIER_2_ASSIST"
    TIER_3_FALLBACK = "TIER_3_FALLBACK"


@dataclass
class DecisionResult:
    """Detailed outcome from the risk gate tier evaluation.

    Attributes:
        tier: Assigned ExecutionTier routing policy.
        risk_score: Composite risk score R in [0.0, 1.0].
        d_impact: Logarithmic downstream blast-radius impact score.
        c_ast: Structural AST confidence score.
        f_tests: Shadow sandbox test failure ratio.
        hard_gates_passed: True if all hard safety invariants passed.
        class_override: True if failure_class requires mandatory Tier 2 review.
        reasons: Human-readable audit explanations for the routing decision.
        u_ast: Normalized structural uncertainty derived from c_ast.
        t_compat: Type compatibility score (1.0 lossless, 0.5 cast, 0.0 incompatible).
        t_risk: Type-cast risk component (1.0 - t_compat).
    """
    tier: ExecutionTier
    risk_score: float
    d_impact: float
    c_ast: float
    f_tests: float
    hard_gates_passed: bool
    class_override: bool
    reasons: List[str] = field(default_factory=list)
    u_ast: float = 0.0
    t_compat: float = 1.0
    t_risk: float = 0.0


def evaluate_patch_tier(
    f_tests: float,
    c_ast: float,
    ast_rule_valid: bool,
    n_downstream: int,
    failure_class: str = "column_rename",
    tier_1_max_risk: Optional[float] = None,
    tier_2_max_risk: Optional[float] = None,
    c_ast_floor: Optional[float] = None,
    t_compat: float = 1.0,
    n_sat: Optional[int] = None,
    w_d_impact: Optional[float] = None,
    w_u_ast: Optional[float] = None,
    w_t_risk: Optional[float] = None,
) -> DecisionResult:
    """Evaluate candidate patch against the full DriftOps decision matrix.

    Decision Workflow:
    1. Evaluate hard safety gates. If ANY fail -> TIER_3_FALLBACK immediately.
    2. Check for mandatory failure class overrides. If active -> TIER_2_ASSIST.
    3. Compute R = w_D*D_impact + w_U*U_ast + w_T*T_risk.
    4. If R < tier_1_max_risk (0.30) -> TIER_1_AUTO_FIX.
    5. If tier_1_max_risk <= R < tier_2_max_risk (0.70) -> TIER_2_ASSIST.
    6. Else (R >= tier_2_max_risk) -> TIER_3_FALLBACK.

    Any threshold, weight or N_SAT left as None is read from Settings.

    Args:
        f_tests: Test failure ratio from shadow execution (0.0 to 1.0).
        c_ast: Structural AST confidence score (0.0 to 1.0).
        ast_rule_valid: Whether AST safety rules were satisfied.
        n_downstream: Count of impacted downstream DAG models.
        failure_class: Diagnostic class of schema drift (default: "column_rename").
        tier_1_max_risk: Tier 1 ceiling (Settings.TIER_1_MAX_RISK, default 0.30).
        tier_2_max_risk: Tier 2 ceiling (Settings.TIER_2_MAX_RISK, default 0.70).
        c_ast_floor: Hard-gate confidence floor (Settings.HARD_GATE_C_AST_FLOOR, default 0.80).
        t_compat: Type compatibility of the applied change (default 1.0: lossless).
        n_sat: D_impact saturation count (Settings.D_IMPACT_N_SAT, default 10).
        w_d_impact, w_u_ast, w_t_risk: Risk weights (Settings.RISK_WEIGHT_*, default 0.4/0.4/0.2).

    Returns:
        DecisionResult containing assigned tier, scores, gate statuses, and reasons.
    """
    settings = get_settings()
    tier_1_max_risk = settings.TIER_1_MAX_RISK if tier_1_max_risk is None else tier_1_max_risk
    tier_2_max_risk = settings.TIER_2_MAX_RISK if tier_2_max_risk is None else tier_2_max_risk
    c_ast_floor = settings.HARD_GATE_C_AST_FLOOR if c_ast_floor is None else c_ast_floor
    n_sat = settings.D_IMPACT_N_SAT if n_sat is None else n_sat
    w_d_impact = settings.RISK_WEIGHT_D_IMPACT if w_d_impact is None else w_d_impact
    w_u_ast = settings.RISK_WEIGHT_U_AST if w_u_ast is None else w_u_ast
    w_t_risk = settings.RISK_WEIGHT_T_RISK if w_t_risk is None else w_t_risk

    # Step 1: Evaluate hard safety gates
    hard_passed, hard_reasons = evaluate_hard_gates(
        f_tests=f_tests,
        c_ast=c_ast,
        ast_rule_valid=ast_rule_valid,
        c_ast_floor=c_ast_floor,
    )

    d_impact = calculate_d_impact(n_downstream, n_sat=n_sat)
    u_ast = calculate_u_ast(c_ast, c_ast_floor)
    t_risk = calculate_t_risk(t_compat)
    risk_score = calculate_risk_score(
        d_impact=d_impact,
        c_ast=c_ast,
        t_compat=t_compat,
        c_ast_floor=c_ast_floor,
        w_d_impact=w_d_impact,
        w_u_ast=w_u_ast,
        w_t_risk=w_t_risk,
    )
    is_class_override = check_class_override(failure_class)

    def _result(tier: ExecutionTier, passed: bool, override: bool, reasons: List[str]) -> DecisionResult:
        return DecisionResult(
            tier=tier,
            risk_score=risk_score,
            d_impact=d_impact,
            c_ast=c_ast,
            f_tests=f_tests,
            hard_gates_passed=passed,
            class_override=override,
            reasons=reasons,
            u_ast=u_ast,
            t_compat=t_compat,
            t_risk=t_risk,
        )

    # If hard gates failed, route immediately to Tier 3 Fallback
    if not hard_passed:
        return _result(ExecutionTier.TIER_3_FALLBACK, False, is_class_override, hard_reasons)

    # Mandatory class overrides (e.g. column deletion, narrowing cast)
    if is_class_override:
        return _result(
            ExecutionTier.TIER_2_ASSIST,
            True,
            True,
            [f"Mandatory Tier 2 Assist override triggered by high-impact drift class '{failure_class}'"],
        )

    # Evaluate risk score boundaries
    components = f"(D_impact={d_impact:.4f}, U_ast={u_ast:.4f}, T_risk={t_risk:.4f})"
    if risk_score < tier_1_max_risk:
        assigned_tier = ExecutionTier.TIER_1_AUTO_FIX
        reasons = [
            f"Risk score {risk_score:.4f} {components} is below Tier 1 ceiling {tier_1_max_risk:.2f}; "
            "safe for autonomous inline patch"
        ]
    elif risk_score < tier_2_max_risk:
        assigned_tier = ExecutionTier.TIER_2_ASSIST
        reasons = [
            f"Risk score {risk_score:.4f} {components} within bounded range "
            f"[{tier_1_max_risk:.2f}, {tier_2_max_risk:.2f}); PR review required"
        ]
    else:
        assigned_tier = ExecutionTier.TIER_3_FALLBACK
        reasons = [
            f"Risk score {risk_score:.4f} {components} meets or exceeds Tier 3 threshold "
            f"{tier_2_max_risk:.2f}; patch rejected"
        ]

    return _result(assigned_tier, True, False, reasons)
