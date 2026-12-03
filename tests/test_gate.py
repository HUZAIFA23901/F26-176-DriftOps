"""Unit test suite for DriftOps Safety Gates and Tier Decision Engine.

Tests:
1. Hard safety gate evaluation (src/gate/hard_gates.py)
2. Class overrides for high-risk drift classes (src/gate/hard_gates.py)
3. DAG blast-radius and risk calculation (src/gate/risk_calculator.py)
4. Execution tier decision routing (src/gate/decision_engine.py)

Project ID: F26-176-DriftOps
Module: tests/test_gate.py
"""

import pytest

from src.gate.hard_gates import evaluate_hard_gates, check_class_override
from src.gate.risk_calculator import (
    calculate_d_impact,
    calculate_risk_score,
    calculate_t_risk,
    calculate_u_ast,
    explain_risk_breakdown,
)
from src.gate.decision_engine import (
    ExecutionTier,
    DecisionResult,
    evaluate_patch_tier,
)


# ==============================================================================
# 1. Hard Safety Gate Tests
# ==============================================================================

def test_hard_gates_passing():
    """Verify hard gates pass when F_tests=0.0, C_AST=0.90, rule_valid=True."""
    passed, reasons = evaluate_hard_gates(
        f_tests=0.0,
        c_ast=0.90,
        ast_rule_valid=True,
        c_ast_floor=0.80,
    )
    assert passed is True
    assert reasons == []


def test_hard_gates_failing_f_tests():
    """Verify hard gates fail when shadow tests fail (F_tests > 0.0)."""
    passed, reasons = evaluate_hard_gates(
        f_tests=0.25,
        c_ast=0.95,
        ast_rule_valid=True,
        c_ast_floor=0.80,
    )
    assert passed is False
    assert any("F_tests" in r for r in reasons)


def test_hard_gates_failing_c_ast_floor():
    """Verify hard gates fail when C_AST is below the safety floor (0.80)."""
    passed, reasons = evaluate_hard_gates(
        f_tests=0.0,
        c_ast=0.75,
        ast_rule_valid=True,
        c_ast_floor=0.80,
    )
    assert passed is False
    assert any("C_AST" in r for r in reasons)


def test_hard_gates_failing_ast_rules():
    """Verify hard gates fail when AST safety rules are violated."""
    passed, reasons = evaluate_hard_gates(
        f_tests=0.0,
        c_ast=0.95,
        ast_rule_valid=False,
        c_ast_floor=0.80,
    )
    assert passed is False
    assert any("safety rules violated" in r for r in reasons)


def test_hard_gates_multiple_failures():
    """Verify hard gates collect all failure reasons when multiple invariants fail."""
    passed, reasons = evaluate_hard_gates(
        f_tests=0.50,
        c_ast=0.60,
        ast_rule_valid=False,
        c_ast_floor=0.80,
    )
    assert passed is False
    assert len(reasons) == 3


# ==============================================================================
# 2. Class Override Tests
# ==============================================================================

@pytest.mark.parametrize(
    "failure_class",
    [
        "column_drop",
        "drop_column",
        "column_add",
        "add_column",
        "nullability_shift",
        "type_narrowing",
        "COLUMN_DROP",
        "Nullability_Shift",
    ],
)
def test_check_class_override_positive(failure_class: str):
    """Verify critical drift classes trigger mandatory class override."""
    assert check_class_override(failure_class) is True


@pytest.mark.parametrize(
    "failure_class",
    [
        "column_rename",
        "rename",
        "lossless_type_widen",
        "whitespace_format",
        "",
    ],
)
def test_check_class_override_negative(failure_class: str):
    """Verify safe or non-override classes do not trigger override."""
    assert check_class_override(failure_class) is False


# ==============================================================================
# 3. DAG Impact and Risk Calculator Tests
#    R = 0.4*D_impact + 0.4*U_ast + 0.2*T_risk
#    D_impact = min(1, log2(1+N)/log2(11)), U_ast = clamp((1-C_AST)/0.20, 0, 1), T_risk = 1-T_compat
# ==============================================================================

def test_calculate_d_impact_logarithmic_saturation():
    """Verify logarithmic D_impact with saturation at N_SAT = 10 models."""
    assert calculate_d_impact(0) == 0.0
    assert calculate_d_impact(1) == 0.2891   # log2(2)/log2(11)
    assert calculate_d_impact(2) == 0.4582   # log2(3)/log2(11)
    assert calculate_d_impact(3) == 0.5781   # log2(4)/log2(11)
    assert calculate_d_impact(5) == 0.7472
    assert calculate_d_impact(10) == 1.0
    assert calculate_d_impact(25) == 1.0
    # Configurable saturation point
    assert calculate_d_impact(5, n_sat=5) == 1.0
    assert calculate_d_impact(1, n_sat=1) == 1.0


def test_calculate_u_ast_rescales_passing_range():
    """Verify U_ast maps the passing range [floor, 1] onto [1, 0]."""
    assert calculate_u_ast(1.0) == 0.0
    assert calculate_u_ast(0.80) == 1.0
    assert calculate_u_ast(0.90) == 0.5
    assert calculate_u_ast(0.97) == 0.15
    # Clamped outside the passing range
    assert calculate_u_ast(0.50) == 1.0
    # Custom floor
    assert calculate_u_ast(0.75, c_ast_floor=0.50) == 0.5
    # Degenerate floor of 1.0 does not divide by zero
    assert calculate_u_ast(1.0, c_ast_floor=1.0) == 0.0
    assert calculate_u_ast(0.99, c_ast_floor=1.0) == 1.0


def test_calculate_t_risk():
    """Verify T_risk = 1 - T_compat for lossless, explicit-cast and incompatible types."""
    assert calculate_t_risk(1.0) == 0.0
    assert calculate_t_risk(0.5) == 0.5
    assert calculate_t_risk(0.0) == 1.0


def test_calculate_risk_score_bounds():
    """Verify risk score formula R = 0.4*D_impact + 0.4*U_ast + 0.2*T_risk."""
    # Best case: no blast radius, perfect confidence, lossless type -> R = 0.0
    assert calculate_risk_score(d_impact=0.0, c_ast=1.0, t_compat=1.0) == 0.0

    # Max impact, perfect confidence -> R = 0.4
    assert calculate_risk_score(d_impact=1.0, c_ast=1.0) == 0.40

    # D=0.2891 (1 model), C_AST=0.90 (U=0.5) -> 0.1156 + 0.2 = 0.3156
    assert calculate_risk_score(d_impact=0.2891, c_ast=0.90) == 0.3156

    # Max impact at the floor, lossless -> 0.4 + 0.4 = 0.80
    assert calculate_risk_score(d_impact=1.0, c_ast=0.80) == 0.80

    # Worst case: max impact, floor confidence, incompatible type -> R = 1.0
    assert calculate_risk_score(d_impact=1.0, c_ast=0.80, t_compat=0.0) == 1.0

    # Custom weights
    assert calculate_risk_score(
        d_impact=1.0, c_ast=1.0, t_compat=0.0, w_d_impact=0.5, w_u_ast=0.25, w_t_risk=0.25
    ) == 0.75


# ==============================================================================
# 4. Decision Engine Routing Tests
# ==============================================================================

def test_evaluate_patch_tier_tier_1_auto_fix():
    """Verify route to TIER_1_AUTO_FIX for low-risk, verified repairs."""
    # N=1 (D=0.2891), C_AST=0.95 (U=0.25) -> R = 0.1156 + 0.10 = 0.2156 < 0.30
    res: DecisionResult = evaluate_patch_tier(
        f_tests=0.0,
        c_ast=0.95,
        ast_rule_valid=True,
        n_downstream=1,
        failure_class="column_rename",
    )
    assert res.tier == ExecutionTier.TIER_1_AUTO_FIX
    assert res.hard_gates_passed is True
    assert res.class_override is False
    assert res.risk_score == 0.2156
    assert res.u_ast == 0.25
    assert res.t_risk == 0.0


def test_evaluate_patch_tier_tier_2_assist_by_risk():
    """Verify route to TIER_2_ASSIST for medium-risk repairs (0.30 <= R < 0.70)."""
    # N=3 (D=0.5781), C_AST=0.85 (U=0.75) -> R = 0.2312 + 0.30 = 0.5312
    res: DecisionResult = evaluate_patch_tier(
        f_tests=0.0,
        c_ast=0.85,
        ast_rule_valid=True,
        n_downstream=3,
        failure_class="column_rename",
    )
    assert res.tier == ExecutionTier.TIER_2_ASSIST
    assert res.hard_gates_passed is True
    assert res.class_override is False
    assert 0.30 <= res.risk_score < 0.70


def test_evaluate_patch_tier_tier_2_assist_by_class_override():
    """Verify class override forces TIER_2_ASSIST even when numeric risk is below 0.30."""
    # N=0 (D=0.0), C_AST=1.0 -> R = 0.0, but failure_class is column_drop
    res: DecisionResult = evaluate_patch_tier(
        f_tests=0.0,
        c_ast=1.0,
        ast_rule_valid=True,
        n_downstream=0,
        failure_class="column_drop",
    )
    assert res.tier == ExecutionTier.TIER_2_ASSIST
    assert res.hard_gates_passed is True
    assert res.class_override is True
    assert res.risk_score == 0.0
    assert any("override" in r.lower() for r in res.reasons)


def test_evaluate_patch_tier_tier_3_by_hard_gate_failure():
    """Verify hard gate failure routes immediately to TIER_3_FALLBACK."""
    # F_tests > 0 routes to Tier 3
    res: DecisionResult = evaluate_patch_tier(
        f_tests=0.10,
        c_ast=0.95,
        ast_rule_valid=True,
        n_downstream=0,
        failure_class="column_rename",
    )
    assert res.tier == ExecutionTier.TIER_3_FALLBACK
    assert res.hard_gates_passed is False
    assert any("Hard Gate" in r for r in res.reasons)


def test_evaluate_patch_tier_tier_3_by_high_risk():
    """Verify high risk score (R >= 0.70) routes to TIER_3_FALLBACK."""
    # N=10 (D=1.0), C_AST=0.80 (U=1.0), T_compat=0.5 (T=0.5) -> R = 0.4 + 0.4 + 0.1 = 0.90
    res: DecisionResult = evaluate_patch_tier(
        f_tests=0.0,
        c_ast=0.80,
        ast_rule_valid=True,
        n_downstream=10,
        failure_class="column_rename",
        t_compat=0.5,
    )
    assert res.tier == ExecutionTier.TIER_3_FALLBACK
    assert res.hard_gates_passed is True
    assert res.risk_score == 0.90


# ==============================================================================
# 5. UC-08 Evaluate Risk Gate: Formulas, Overrides, & Tier Assignment
# ==============================================================================

def test_uc08_evaluate_risk_gate_mathematical_formulas():
    """UC-08: Verify mathematical formulas for D_impact, U_ast, T_risk, R and breakdown telemetry."""
    # D_impact = min(1, log2(1+N)/log2(11))
    assert calculate_d_impact(0) == 0.0
    assert calculate_d_impact(1) == 0.2891
    assert calculate_d_impact(3) == 0.5781
    assert calculate_d_impact(10) == 1.00
    assert calculate_d_impact(12) == 1.00

    # Case 1: N=1, C_AST=0.90 (U=0.5), lossless -> R = 0.1156 + 0.2 = 0.3156
    assert calculate_risk_score(d_impact=0.2891, c_ast=0.90, t_compat=1.0) == 0.3156

    # Case 2: N=3, C_AST=0.85 (U=0.75), explicit cast -> R = 0.2312 + 0.3 + 0.1 = 0.6312
    assert calculate_risk_score(d_impact=0.5781, c_ast=0.85, t_compat=0.5) == 0.6312

    # Audit breakdown structure
    breakdown = explain_risk_breakdown(d_impact=0.2891, c_ast=0.90, t_compat=0.5)
    assert breakdown["use_case"] == "UC-08: Evaluate Risk Gate"
    assert breakdown["d_impact"] == 0.2891
    assert breakdown["u_ast"] == 0.5
    assert breakdown["structural_uncertainty"] == 0.5
    assert breakdown["t_risk"] == 0.5
    assert breakdown["contributions"] == {"d_impact": 0.1156, "u_ast": 0.2, "t_risk": 0.1}
    assert breakdown["risk_score"] == 0.4156
    assert "U_ast" in breakdown["formula"] and "T_risk" in breakdown["formula"]
    assert "T_compat=0.50" in breakdown["explanation"]


def test_uc08_class_overrides_mandatory_tier2():
    """UC-08: Verify mandatory class overrides route strictly to TIER_2_ASSIST."""
    override_classes = [
        "column_add",
        "add_column",
        "column_drop",
        "drop_column",
        "nullability_shift",
        "type_narrowing",
        "narrowing_cast",
    ]
    for failure_class in override_classes:
        res = evaluate_patch_tier(
            f_tests=0.0,
            c_ast=0.99,
            ast_rule_valid=True,
            n_downstream=0,
            failure_class=failure_class,
        )
        assert res.tier == ExecutionTier.TIER_2_ASSIST
        assert res.class_override is True
        assert res.hard_gates_passed is True


def test_uc08_execution_tier_assignment_boundaries():
    """UC-08: Verify the concrete tier cases and exact threshold boundaries."""
    # Tier 1: C_AST=0.97 (U=0.15), N=1 (D=0.2891), T_compat=1.0 -> R = 0.1156 + 0.06 = 0.1756
    res_tier1 = evaluate_patch_tier(
        f_tests=0.0, c_ast=0.97, ast_rule_valid=True, n_downstream=1,
        failure_class="column_rename", t_compat=1.0,
    )
    assert res_tier1.tier == ExecutionTier.TIER_1_AUTO_FIX
    assert res_tier1.risk_score == 0.1756

    # Tier 2: C_AST=0.97 (U=0.15), N=10 (D=1.0), T_compat=1.0 -> R = 0.40 + 0.06 = 0.46
    res_tier2 = evaluate_patch_tier(
        f_tests=0.0, c_ast=0.97, ast_rule_valid=True, n_downstream=10,
        failure_class="column_rename", t_compat=1.0,
    )
    assert res_tier2.tier == ExecutionTier.TIER_2_ASSIST
    assert res_tier2.risk_score == 0.46

    # Tier 3: C_AST=0.80 (U=1.0), N=10 (D=1.0), T_compat=0.5 -> R = 0.40 + 0.40 + 0.10 = 0.90
    res_tier3 = evaluate_patch_tier(
        f_tests=0.0, c_ast=0.80, ast_rule_valid=True, n_downstream=10,
        failure_class="column_rename", t_compat=0.5,
    )
    assert res_tier3.tier == ExecutionTier.TIER_3_FALLBACK
    assert res_tier3.risk_score == 0.90

    # R exactly 0.30 (N=0, C_AST=0.85) is Tier 2, not Tier 1
    res_edge_1 = evaluate_patch_tier(
        f_tests=0.0, c_ast=0.85, ast_rule_valid=True, n_downstream=0, failure_class="column_rename",
    )
    assert res_edge_1.risk_score == 0.30
    assert res_edge_1.tier == ExecutionTier.TIER_2_ASSIST

    # R exactly 0.70 (N=10, C_AST=0.85) is Tier 3, not Tier 2
    res_edge_2 = evaluate_patch_tier(
        f_tests=0.0, c_ast=0.85, ast_rule_valid=True, n_downstream=10, failure_class="column_rename",
    )
    assert res_edge_2.risk_score == 0.70
    assert res_edge_2.tier == ExecutionTier.TIER_3_FALLBACK


def test_uc08_all_three_tiers_reachable_after_hard_gates():
    """Sweep the passing region (F_tests=0, C_AST >= 0.80, rules valid) and prove every tier is reachable.

    Under the old formula R = 0.5*D_impact + 0.5*(1 - C_AST), Tier 1 required N <= 1 and
    Tier 3 by risk required N >= 5 with C_AST exactly 0.80.
    """
    c_ast_grid = [round(0.80 + 0.01 * i, 2) for i in range(21)]  # 0.80 .. 1.00
    n_grid = list(range(0, 16))
    t_grid = [1.0, 0.5, 0.0]

    reached = {t: set() for t in t_grid}
    tier_1_max_n = 0
    tier_3_c_ast = set()

    for t_compat in t_grid:
        for c_ast in c_ast_grid:
            for n in n_grid:
                res = evaluate_patch_tier(
                    f_tests=0.0, c_ast=c_ast, ast_rule_valid=True, n_downstream=n,
                    failure_class="column_rename", t_compat=t_compat,
                )
                assert res.hard_gates_passed is True
                assert res.class_override is False
                assert 0.0 <= res.risk_score <= 1.0
                reached[t_compat].add(res.tier)
                if res.tier == ExecutionTier.TIER_1_AUTO_FIX:
                    tier_1_max_n = max(tier_1_max_n, n)
                if res.tier == ExecutionTier.TIER_3_FALLBACK:
                    tier_3_c_ast.add(c_ast)

    all_tiers = {
        ExecutionTier.TIER_1_AUTO_FIX,
        ExecutionTier.TIER_2_ASSIST,
        ExecutionTier.TIER_3_FALLBACK,
    }
    # Even without any type-cast risk, all three tiers are reachable
    assert reached[1.0] == all_tiers
    assert set().union(*reached.values()) == all_tiers
    # Tier 1 is no longer limited to N <= 1, and Tier 3 is not limited to C_AST == 0.80
    assert tier_1_max_n >= 3
    assert len(tier_3_c_ast) > 1


def test_uc08_risk_monotonic_in_each_component():
    """R never decreases when blast radius grows, confidence drops, or type compatibility drops."""
    base = dict(f_tests=0.0, ast_rule_valid=True, failure_class="column_rename")
    for t_compat in (1.0, 0.5, 0.0):
        for c_ast in (0.80, 0.90, 1.0):
            risks = [
                evaluate_patch_tier(c_ast=c_ast, n_downstream=n, t_compat=t_compat, **base).risk_score
                for n in range(0, 12)
            ]
            assert risks == sorted(risks)
    for n in (0, 3, 10):
        by_conf = [
            evaluate_patch_tier(c_ast=c, n_downstream=n, **base).risk_score
            for c in (1.0, 0.95, 0.90, 0.85, 0.80)
        ]
        assert by_conf == sorted(by_conf)
        by_type = [
            evaluate_patch_tier(c_ast=0.9, n_downstream=n, t_compat=t, **base).risk_score
            for t in (1.0, 0.5, 0.0)
        ]
        assert by_type == sorted(by_type)


def test_evaluate_patch_tier_uses_explicit_overrides():
    """Explicit thresholds, weights and N_SAT override the Settings defaults."""
    res = evaluate_patch_tier(
        f_tests=0.0, c_ast=1.0, ast_rule_valid=True, n_downstream=5,
        failure_class="column_rename", n_sat=5, w_d_impact=1.0, w_u_ast=0.0, w_t_risk=0.0,
        tier_1_max_risk=0.5, tier_2_max_risk=0.9,
    )
    assert res.d_impact == 1.0
    assert res.risk_score == 1.0
    assert res.tier == ExecutionTier.TIER_3_FALLBACK


def test_hard_gates_and_overrides_take_precedence_over_risk():
    """A near-zero R cannot rescue a failed hard gate, and an override class stays Tier 2 at high R."""
    gated = evaluate_patch_tier(
        f_tests=0.0, c_ast=0.79, ast_rule_valid=True, n_downstream=0, failure_class="column_rename",
    )
    assert gated.tier == ExecutionTier.TIER_3_FALLBACK
    assert gated.hard_gates_passed is False

    override = evaluate_patch_tier(
        f_tests=0.0, c_ast=0.80, ast_rule_valid=True, n_downstream=10,
        failure_class="column_drop", t_compat=0.0,
    )
    assert override.risk_score == 1.0
    assert override.tier == ExecutionTier.TIER_2_ASSIST


def test_gate_boundary_and_degenerate_inputs():
    """Verify edge cases for degenerate floor, negative downstream count, and override normalization."""
    from src.gate import (
        DEFAULT_C_AST_FLOOR,
        DEFAULT_N_SAT,
        MANDATORY_OVERRIDE_CLASSES,
        check_class_override,
        evaluate_hard_gates,
    )

    assert DEFAULT_C_AST_FLOOR == 0.80
    assert DEFAULT_N_SAT == 10
    assert "column_drop" in MANDATORY_OVERRIDE_CLASSES

    # Degenerate c_ast_floor == 1.0 should not divide by zero
    assert calculate_u_ast(1.0, c_ast_floor=1.0) == 0.0
    assert calculate_u_ast(0.95, c_ast_floor=1.0) == 1.0

    # Negative downstream model counts clamp cleanly to 0.0
    assert calculate_d_impact(-3) == 0.0

    # Whitespace/case normalization and empty string handling
    assert check_class_override("  Column_Drop  ") is True
    assert check_class_override("") is False

    # Simultaneous hard gate violations report all three reasons
    passed, reasons = evaluate_hard_gates(f_tests=0.2, c_ast=0.5, ast_rule_valid=False)
    assert passed is False
    assert len(reasons) == 3
