"""Risk Score Calculator for DriftOps.

Implements mathematical formulations for Use Case:
    UC-08 Evaluate Risk Gate

The risk score is only evaluated for patches that have already passed the hard
gates (F_tests == 0, C_AST >= C_AST_FLOOR, AST rules valid). Each component is
therefore normalised over the range a passing patch can actually occupy:

    U_ast    = clamp((1 - C_AST) / (1 - C_AST_FLOOR), 0, 1)
               Rescales the passing confidence range [C_AST_FLOOR, 1] onto [1, 0].
    D_impact = min(1, log2(1 + N_downstream) / log2(1 + N_SAT))     (N_SAT = 10)
               Logarithmic blast radius: the first few dependants matter most.
    T_risk   = 1 - T_compat
               0 for lossless types, 0.5 for an explicit cast, 1 for incompatible.

    R = w_D * D_impact + w_U * U_ast + w_T * T_risk      (default 0.4 / 0.4 / 0.2)

Project ID: F26-176-DriftOps
Module: src/gate/risk_calculator.py
"""

import math
from typing import Any, Dict

# Default model parameters (overridable through src.config.Settings)
DEFAULT_C_AST_FLOOR = 0.80  # Minimum C_AST required by Hard Gate 2
DEFAULT_N_SAT = 10          # Downstream model count where D_impact saturates to 1.0
DEFAULT_W_D_IMPACT = 0.4    # Weight of logarithmic blast-radius impact
DEFAULT_W_U_AST = 0.4       # Weight of normalized structural AST uncertainty
DEFAULT_W_T_RISK = 0.2      # Weight of type-compatibility risk (1 - T_compat)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def calculate_d_impact(n_downstream: int, n_sat: int = DEFAULT_N_SAT) -> float:
    """Compute the logarithmic DAG blast-radius score (UC-08).

    Formula:
        D_impact = min(1.0, log2(1 + n_downstream) / log2(1 + n_sat))

    Args:
        n_downstream: Number of direct and indirect downstream dbt models impacted.
        n_sat: Downstream count at which impact saturates to 1.0 (default: 10).

    Returns:
        Float score in [0.0, 1.0], reaching 1.0 for n_downstream >= n_sat.
    """
    if n_downstream <= 0:
        return 0.0
    n_sat = max(1, int(n_sat))
    raw_impact = math.log2(1 + n_downstream) / math.log2(1 + n_sat)
    return round(_clamp01(raw_impact), 4)


def calculate_u_ast(c_ast: float, c_ast_floor: float = DEFAULT_C_AST_FLOOR) -> float:
    """Compute normalised structural uncertainty U_ast (UC-08).

    Formula:
        U_ast = clamp((1 - C_AST) / (1 - C_AST_FLOOR), 0, 1)

    A patch at the hard-gate floor gets U_ast = 1.0 and a perfect C_AST = 1.0
    gets U_ast = 0.0, so the full [0, 1] range is used by passing patches.

    Args:
        c_ast: Structural AST confidence score (0.0 to 1.0).
        c_ast_floor: Hard-gate confidence floor (default: 0.80).

    Returns:
        Float score in [0.0, 1.0].
    """
    c = _clamp01(c_ast)
    span = 1.0 - c_ast_floor
    if span <= 0.0:
        # Degenerate floor of 1.0: only a perfect score carries no uncertainty.
        return 0.0 if c >= 1.0 else 1.0
    return round(_clamp01((1.0 - c) / span), 4)


def calculate_t_risk(t_compat: float) -> float:
    """Compute type-cast risk T_risk = 1 - T_compat (UC-08).

    Args:
        t_compat: Type compatibility (1.0 lossless, 0.5 explicit cast, 0.0 incompatible).

    Returns:
        Float score in [0.0, 1.0].
    """
    return round(1.0 - _clamp01(t_compat), 4)


def calculate_risk_score(
    d_impact: float,
    c_ast: float,
    t_compat: float = 1.0,
    c_ast_floor: float = DEFAULT_C_AST_FLOOR,
    w_d_impact: float = DEFAULT_W_D_IMPACT,
    w_u_ast: float = DEFAULT_W_U_AST,
    w_t_risk: float = DEFAULT_W_T_RISK,
) -> float:
    """Compute normalised composite deployment risk score R in [0.0, 1.0] (UC-08).

    Formula:
        R = w_D * D_impact + w_U * U_ast + w_T * (1 - T_compat)

    Args:
        d_impact: Blast radius impact score (0.0 to 1.0).
        c_ast: Structural AST confidence score (0.0 to 1.0).
        t_compat: Type compatibility of the applied change (default 1.0: lossless).
        c_ast_floor: Hard-gate confidence floor used to rescale C_AST (default 0.80).
        w_d_impact: Weight of D_impact (default 0.4).
        w_u_ast: Weight of U_ast (default 0.4).
        w_t_risk: Weight of T_risk (default 0.2).

    Returns:
        Risk score clamped to [0.0, 1.0].
    """
    u_ast = calculate_u_ast(c_ast, c_ast_floor)
    t_risk = calculate_t_risk(t_compat)
    risk = (w_d_impact * _clamp01(d_impact)) + (w_u_ast * u_ast) + (w_t_risk * t_risk)
    return round(_clamp01(risk), 4)


def explain_risk_breakdown(
    d_impact: float,
    c_ast: float,
    t_compat: float = 1.0,
    c_ast_floor: float = DEFAULT_C_AST_FLOOR,
    w_d_impact: float = DEFAULT_W_D_IMPACT,
    w_u_ast: float = DEFAULT_W_U_AST,
    w_t_risk: float = DEFAULT_W_T_RISK,
) -> Dict[str, Any]:
    """Provide a structured mathematical breakdown for UC-08 telemetry and audit logging.

    Args:
        d_impact: Blast radius impact score (0.0 to 1.0).
        c_ast: Structural AST confidence score (0.0 to 1.0).
        t_compat: Type compatibility of the applied change (default 1.0).
        c_ast_floor: Hard-gate confidence floor (default 0.80).
        w_d_impact, w_u_ast, w_t_risk: Component weights.

    Returns:
        Dictionary containing each component, its weighted contribution, the
        formula string and the final risk score.
    """
    u_ast = calculate_u_ast(c_ast, c_ast_floor)
    t_risk = calculate_t_risk(t_compat)
    risk = calculate_risk_score(
        d_impact=d_impact,
        c_ast=c_ast,
        t_compat=t_compat,
        c_ast_floor=c_ast_floor,
        w_d_impact=w_d_impact,
        w_u_ast=w_u_ast,
        w_t_risk=w_t_risk,
    )
    contributions = {
        "d_impact": round(w_d_impact * _clamp01(d_impact), 4),
        "u_ast": round(w_u_ast * u_ast, 4),
        "t_risk": round(w_t_risk * t_risk, 4),
    }

    return {
        "use_case": "UC-08: Evaluate Risk Gate",
        "d_impact": d_impact,
        "c_ast": c_ast,
        "c_ast_floor": c_ast_floor,
        "u_ast": u_ast,
        # Kept for backwards compatibility: structural uncertainty is now U_ast.
        "structural_uncertainty": u_ast,
        "t_compat": t_compat,
        "t_risk": t_risk,
        "weights": {"d_impact": w_d_impact, "u_ast": w_u_ast, "t_risk": w_t_risk},
        "contributions": contributions,
        "risk_score": risk,
        "formula": (
            f"R = {w_d_impact:g}*D_impact + {w_u_ast:g}*U_ast + {w_t_risk:g}*T_risk, "
            f"U_ast = clamp((1 - C_AST) / (1 - {c_ast_floor:g}), 0, 1), T_risk = 1 - T_compat"
        ),
        "explanation": (
            f"Composite risk R={risk:.4f} = {contributions['d_impact']:.4f} (blast radius D_impact={d_impact:.4f}) "
            f"+ {contributions['u_ast']:.4f} (structural uncertainty U_ast={u_ast:.4f} from C_AST={c_ast:.4f}) "
            f"+ {contributions['t_risk']:.4f} (type-cast risk T_risk={t_risk:.4f} from T_compat={t_compat:.2f})."
        ),
    }
