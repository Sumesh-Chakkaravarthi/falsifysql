"""Gate 2: Statistical Regime (PELT), TabICLv2/MAPIE Conformal Plausibility & SHAP Attribution."""

from falsifysql.gate2.attribution import check_shadow_invariants, compute_slice_shap_attributions
from falsifysql.gate2.changepoint import detect_pelt_changepoints
from falsifysql.gate2.conformal import ConformalPlausibilityModel
from falsifysql.gate2.verifier import Gate2Verifier

__all__ = [
    "ConformalPlausibilityModel",
    "Gate2Verifier",
    "check_shadow_invariants",
    "compute_slice_shap_attributions",
    "detect_pelt_changepoints",
]
