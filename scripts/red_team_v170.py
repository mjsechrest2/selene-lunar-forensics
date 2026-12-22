"""SELENE v1.7.0 — 6-Gate Quantitative Red-Team Verification Protocol.

Designed to reject co-registration shift artifacts (e.g., B22-HR-W22-06) and
separate steep-walled lava-tube skylights from fresh simple impact craters and
positive-relief boulder shadows across multi-illumination lunar imagery.

Gates:
  1. Multi-Pass Co-Registration Quality (CFOG mod-180 orientation + PSR + shadow-lock)
  2. High-Sun Persistent Dark-Core Overlap (i <= 40 deg)
  3. Shadow-Derived Apparent d/D Ratio (d_app = L_true / tan(i))
  4. Rim & Ejecta Bright-Halo Rejection (rimless pit check)
  5. Shadow-Edge Sharpness (10-90% transition width)
  6. Scale-Gated Multi-Sensor Auxiliary Checks (Diviner >= 50 m, Mini-RF >= 25 m)
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional, Tuple

import numpy as np


# --- Gate thresholds (documented in SELENE v1.7.0 Red-Team Protocol) ---
GATE1_MIN_INLIERS = 12
GATE1_PASS_RMSE_PX = 0.5
GATE1_FAIL_RMSE_PX = 1.0
GATE1_MAX_SHIFT_FRAC_D = 0.25
GATE1_MIN_PSR = 4.0
GATE1_SHADOW_LOCK_DOT = 0.8
GATE1_SHADOW_LOCK_MIN_M = 2.0

GATE2_HIGH_SUN_MAX_INC_DEG = 40.0
GATE2_PASS_DARK_FRAC = 0.40
GATE2_FAIL_DARK_FRAC = 0.20
GATE2_MAX_CENTROID_OFFSET_D = 0.15

GATE3_STRONG_DD = 0.60
GATE3_PASS_DD = 0.45
GATE3_FAIL_DD = 0.25

GATE4_PASS_RIM_RATIO = 1.15
GATE4_FAIL_RIM_RATIO = 1.30
GATE4_FAIL_AZIMUTH_DEG = 180.0

GATE5_PASS_EDGE_PX = 1.5
GATE5_FAIL_EDGE_PX = 3.0

DIVINER_MIN_DIAMETER_M = 50.0
DIVINER_PASS_DELTA_T_K = 15.0
MINIRF_MIN_DIAMETER_M = 25.0
MINIRF_EJECTA_CPR_LOW = 0.50
MINIRF_EJECTA_CPR_HIGH = 0.64


def cfog_orientation_map(image: np.ndarray, shadow_threshold: float = 0.08) -> np.ndarray:
    """Compute a shadow-masked, polarity-invariant orientation map (mod 180 deg).

    Folding gradient direction modulo 180 deg prevents descriptor inversion when
    solar azimuth flips ~180 deg between LROC passes (sunlit rim <-> shadowed rim).
    Returns array of shape (H, W, 2) with [cos(2*theta), sin(2*theta)] weighted by
    gradient magnitude, zeroed inside cast shadows.
    """
    img = np.asarray(image, dtype=np.float32)
    gy, gx = np.gradient(img)
    mag = np.hypot(gx, gy)
    theta = np.arctan2(gy, gx) % math.pi  # mod 180 deg
    mask = (img >= shadow_threshold).astype(np.float32)
    w = mag * mask
    out = np.stack([w * np.cos(2.0 * theta), w * np.sin(2.0 * theta)], axis=-1)
    return out


def fft_phase_correlation_shift(
    ref_img: np.ndarray,
    mov_img: np.ndarray,
    shadow_threshold: float = 0.08,
) -> Dict[str, float]:
    """Estimate (dy, dx) shift and peak-to-sidelobe ratio (PSR) using CFOG maps."""
    a = cfog_orientation_map(ref_img, shadow_threshold)
    b = cfog_orientation_map(mov_img, shadow_threshold)
    # Combine the two polarity-invariant channels in Fourier domain
    cross = np.zeros(ref_img.shape, dtype=np.complex64)
    for ch in range(2):
        fa = np.fft.fft2(a[..., ch])
        fb = np.fft.fft2(b[..., ch])
        c = fa * np.conj(fb)
        denom = np.abs(c) + 1e-8
        cross += c / denom
    corr = np.abs(np.fft.ifft2(cross))
    peak_idx = np.unravel_index(int(np.argmax(corr)), corr.shape)
    peak_val = float(corr[peak_idx])
    h, w = corr.shape
    dy = peak_idx[0] if peak_idx[0] <= h // 2 else peak_idx[0] - h
    dx = peak_idx[1] if peak_idx[1] <= w // 2 else peak_idx[1] - w

    # Exclude 5x5 peak neighborhood for sidelobe statistics
    sl = corr.copy()
    for oy in range(-2, 3):
        for ox in range(-2, 3):
            sl[(peak_idx[0] + oy) % h, (peak_idx[1] + ox) % w] = np.nan
    sidelobe_mean = float(np.nanmean(sl))
    sidelobe_std = float(np.nanstd(sl)) + 1e-8
    psr = (peak_val - sidelobe_mean) / sidelobe_std
    return {"dy_px": float(dy), "dx_px": float(dx), "psr": round(psr, 3)}


def evaluate_gate1_coregistration(
    inlier_count: int,
    rmse_px: float,
    shift_m: float,
    diameter_m: float,
    psr: float,
    shift_vec_m: Optional[Tuple[float, float]] = None,
    sun_vec_1: Optional[Tuple[float, float]] = None,
    sun_vec_2: Optional[Tuple[float, float]] = None,
) -> Dict[str, Any]:
    """Gate 1: Multi-pass co-registration quality + shadow-lock bias check."""
    reasons = []
    status = "PASS"

    if inlier_count < GATE1_MIN_INLIERS:
        status = "FAIL"
        reasons.append(f"inliers={inlier_count}<{GATE1_MIN_INLIERS}")
    if rmse_px > GATE1_FAIL_RMSE_PX:
        status = "FAIL"
        reasons.append(f"rmse_px={rmse_px:.2f}>{GATE1_FAIL_RMSE_PX}")
    elif rmse_px > GATE1_PASS_RMSE_PX and status == "PASS":
        status = "WARN"
        reasons.append(f"rmse_px={rmse_px:.2f} in (0.5, 1.0]")
    if diameter_m > 0 and shift_m >= GATE1_MAX_SHIFT_FRAC_D * diameter_m:
        status = "FAIL"
        reasons.append(f"shift_m={shift_m:.2f}>=0.25*D ({0.25*diameter_m:.2f}m)")
    if psr < GATE1_MIN_PSR:
        status = "FAIL"
        reasons.append(f"psr={psr:.2f}<{GATE1_MIN_PSR}")

    suspect_shadow_lock = False
    if shift_vec_m is not None and sun_vec_1 is not None and sun_vec_2 is not None:
        v_norm = math.hypot(shift_vec_m[0], shift_vec_m[1])
        ds = (sun_vec_1[0] - sun_vec_2[0], sun_vec_1[1] - sun_vec_2[1])
        ds_norm = math.hypot(ds[0], ds[1])
        if v_norm > GATE1_SHADOW_LOCK_MIN_M and ds_norm > 1e-6:
            dot_abs = abs(shift_vec_m[0] * ds[0] + shift_vec_m[1] * ds[1]) / (v_norm * ds_norm)
            if dot_abs > GATE1_SHADOW_LOCK_DOT:
                suspect_shadow_lock = True
                status = "FAIL"
                reasons.append(f"SUSPECT_SHADOW_LOCK(align={dot_abs:.2f}, shift={v_norm:.2f}m)")

    return {
        "gate": "G1_COREGISTRATION",
        "status": status,
        "suspect_shadow_lock": suspect_shadow_lock,
        "reasons": reasons,
    }


def evaluate_gate2_high_sun_core(
    incidence_deg: float,
    dark_frac_aperture: float,
    centroid_offset_m: float,
    diameter_m: float,
) -> Dict[str, Any]:
    """Gate 2: High-sun persistent dark-core overlap (i <= 40 deg)."""
    if incidence_deg > GATE2_HIGH_SUN_MAX_INC_DEG:
        return {
            "gate": "G2_HIGH_SUN_CORE",
            "status": "SKIP_HIGH_INC",
            "reasons": [f"incidence={incidence_deg:.1f}>{GATE2_HIGH_SUN_MAX_INC_DEG}"],
        }
    reasons = []
    if dark_frac_aperture < GATE2_FAIL_DARK_FRAC:
        return {
            "gate": "G2_HIGH_SUN_CORE",
            "status": "FAIL",
            "reasons": [f"dark_frac={dark_frac_aperture:.3f}<{GATE2_FAIL_DARK_FRAC}"],
        }
    offset_limit = GATE2_MAX_CENTROID_OFFSET_D * max(diameter_m, 1e-6)
    if centroid_offset_m > offset_limit:
        return {
            "gate": "G2_HIGH_SUN_CORE",
            "status": "FAIL",
            "reasons": [f"centroid_offset={centroid_offset_m:.2f}m>{offset_limit:.2f}m"],
        }
    if dark_frac_aperture >= GATE2_PASS_DARK_FRAC:
        return {"gate": "G2_HIGH_SUN_CORE", "status": "PASS", "reasons": reasons}
    return {
        "gate": "G2_HIGH_SUN_CORE",
        "status": "REVIEW",
        "reasons": [f"dark_frac={dark_frac_aperture:.3f} in [0.20, 0.40)"],
    }


def evaluate_gate3_apparent_dd(
    shadow_length_m: float,
    incidence_deg: float,
    diameter_m: float,
) -> Dict[str, Any]:
    """Gate 3: Shadow-derived apparent depth-to-diameter ratio d/D = L / tan(i) / D."""
    tan_i = math.tan(math.radians(incidence_deg))
    if tan_i <= 1e-6 or diameter_m <= 0:
        return {"gate": "G3_APPARENT_DD", "status": "FAIL", "d_over_D": 0.0, "reasons": ["invalid_geometry"]}
    d_app = shadow_length_m / tan_i
    dd = d_app / diameter_m
    if dd >= GATE3_STRONG_DD:
        status, reasons = "PASS", [f"strong_shaft(d/D={dd:.3f}>={GATE3_STRONG_DD})"]
    elif dd >= GATE3_PASS_DD:
        status, reasons = "PASS", [f"skylight_candidate(d/D={dd:.3f}>={GATE3_PASS_DD})"]
    elif dd <= GATE3_FAIL_DD:
        status, reasons = "FAIL", [f"simple_crater(d/D={dd:.3f}<={GATE3_FAIL_DD})"]
    else:
        status, reasons = "REVIEW", [f"ambiguous(d/D={dd:.3f} in (0.25, 0.45))"]
    return {
        "gate": "G3_APPARENT_DD",
        "status": status,
        "apparent_depth_m": round(d_app, 2),
        "d_over_D": round(dd, 3),
        "reasons": reasons,
    }


def evaluate_gate4_rim_halo(
    rim_to_bg_ratio: float,
    bright_rim_azimuth_deg: float = 0.0,
    has_ejecta_apron: bool = False,
) -> Dict[str, Any]:
    """Gate 4: Rimless pit check rejecting bright-rimmed fresh impact craters."""
    reasons = []
    if has_ejecta_apron:
        return {"gate": "G4_RIM_HALO", "status": "FAIL", "reasons": ["ejecta_apron_present"]}
    if rim_to_bg_ratio >= GATE4_FAIL_RIM_RATIO and bright_rim_azimuth_deg >= GATE4_FAIL_AZIMUTH_DEG:
        return {
            "gate": "G4_RIM_HALO",
            "status": "FAIL",
            "reasons": [f"bright_rim={rim_to_bg_ratio:.2f}>={GATE4_FAIL_RIM_RATIO} over {bright_rim_azimuth_deg:.0f}deg"],
        }
    if rim_to_bg_ratio <= GATE4_PASS_RIM_RATIO:
        return {"gate": "G4_RIM_HALO", "status": "PASS", "reasons": reasons}
    return {
        "gate": "G4_RIM_HALO",
        "status": "REVIEW",
        "reasons": [f"rim_to_bg={rim_to_bg_ratio:.2f} in (1.15, 1.30)"],
    }


def evaluate_gate5_edge_sharpness(transition_width_px: float) -> Dict[str, Any]:
    """Gate 5: Shadow-edge sharpness (10-90% intensity transition width in pixels)."""
    if transition_width_px <= GATE5_PASS_EDGE_PX:
        return {"gate": "G5_EDGE_SHARPNESS", "status": "PASS", "reasons": []}
    if transition_width_px >= GATE5_FAIL_EDGE_PX:
        return {
            "gate": "G5_EDGE_SHARPNESS",
            "status": "FAIL",
            "reasons": [f"gradual_bowl_wall(w10_90={transition_width_px:.2f}px>={GATE5_FAIL_EDGE_PX}px)"],
        }
    return {
        "gate": "G5_EDGE_SHARPNESS",
        "status": "REVIEW",
        "reasons": [f"w10_90={transition_width_px:.2f}px in (1.5, 3.0)"],
    }


def evaluate_gate6_multisensor(
    diameter_m: float,
    diviner_delta_t_k: Optional[float] = None,
    minirf_halo_cpr: Optional[float] = None,
) -> Dict[str, Any]:
    """Gate 6: Scale-gated Diviner thermal and Mini-RF CPR auxiliary checks."""
    out: Dict[str, Any] = {"gate": "G6_MULTISENSOR", "status": "PASS", "reasons": []}
    if diameter_m < DIVINER_MIN_DIAMETER_M:
        out["diviner"] = "DIVINER_NA_SUBPIXEL"
    elif diviner_delta_t_k is None:
        out["diviner"] = "DIVINER_UNAVAILABLE"
    elif diviner_delta_t_k >= DIVINER_PASS_DELTA_T_K:
        out["diviner"] = "PASS"
    else:
        out["diviner"] = "FAIL"
        out["status"] = "FAIL"
        out["reasons"].append(f"diviner_dT={diviner_delta_t_k:.1f}K<{DIVINER_PASS_DELTA_T_K}K")

    if diameter_m < MINIRF_MIN_DIAMETER_M:
        out["minirf"] = "MINIRF_NA_SUBPIXEL"
    elif minirf_halo_cpr is None:
        out["minirf"] = "MINIRF_UNAVAILABLE"
    elif minirf_halo_cpr >= MINIRF_EJECTA_CPR_LOW:
        out["minirf"] = "FLAG_FRESH_EJECTA_CPR"
        if out["status"] == "PASS":
            out["status"] = "REVIEW"
        out["reasons"].append(f"minirf_cpr={minirf_halo_cpr:.2f} in fresh ejecta range [{MINIRF_EJECTA_CPR_LOW}, {MINIRF_EJECTA_CPR_HIGH}]")
    else:
        out["minirf"] = "PASS"
    return out
