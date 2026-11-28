"""Authoritative Python core for the Armada Fee Model.

Pure standard-library Python (zero third-party dependencies) so the exact same
formulas execute in:
  1. Standard Python / pytest verification
  2. JupyterLab / Voilà (armada_fee_model.ipynb)
  3. Browser-native Pyodide WebAssembly SPA (index.html)

No duplicated formulas exist anywhere in JS or notebook cells.
"""

from __future__ import annotations

import datetime
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

ProfileId = Literal[1, 2, 3, 4]

PROFILE_LABELS: dict[int, str] = {
    1: "Railgun",
    2: "PP v1",
    3: "PP v2",
    4: "Custom",
}


def _parse_iso(date_str: str) -> datetime.date:
    return datetime.date.fromisoformat(date_str)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _safe_div(num: float, den: float) -> float | None:
    if den == 0:
        return None
    return num / den


@dataclass(frozen=True)
class ModelLevers:
    """All interactive (yellow-cell) parameters from Baselines, Armada model, and Ideas."""

    # Baselines window levers
    window_start: str = "2025-12-01"
    window_end_month: str = "2026-11-01"
    data_end_date: str = "2026-11-27"
    railgun_internal_start: str = "2026-05-01"
    railgun_internal_end_month: str = "2026-10-01"
    pp_v2_window_start: str = "2026-10-19"
    railgun_protocol_fee_bps: float = 25.0

    # Armada model levers
    model_tvl_usd: float = 1_000_000_000.0
    activity_profile: int = 1  # 1 Railgun, 2 PP v1, 3 PP v2, 4 Custom
    custom_inflow_turnover: float = 3.0
    custom_internal_txs_per_1m_month: float = 150.0
    custom_edge_txs_per_1m_month: float = 40.0
    aave_usdc_apy: float | None = None  # None -> latest Aave rates USDC APY
    yield_opt_in_share: float = 0.30
    s1_shield_fee_bps: float = 50.0
    s1_s2_yield_fee: float = 0.15
    s2_internal_tx_fee_usd: float = 0.50
    s3_yield_take: float = 0.20
    s3_s4_aave_deploy_share: float = 1.0
    s4_edge_fee_bps: float = 10.0
    s4_internal_tx_fee_usd: float = 0.25
    s4_yield_take: float = 0.15
    wind_down_threshold_usd: float = 10_000.0

    # Optional overrides for Ideas assumptions: {idea_key: {"v1": float, "v2": float}}
    idea_overrides: dict[str, dict[str, float]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.activity_profile not in (1, 2, 3, 4):
            raise ValueError(f"activity_profile must be 1..4, got {self.activity_profile}")
        if self.model_tvl_usd < 0:
            raise ValueError("model_tvl_usd must be non-negative")
        ws = _parse_iso(self.window_start)
        we = _parse_iso(self.window_end_month)
        de = _parse_iso(self.data_end_date)
        p2s = _parse_iso(self.pp_v2_window_start)
        if ws > we:
            raise ValueError("window_start must be <= window_end_month")
        if de < ws:
            raise ValueError("data_end_date must be >= window_start")
        if de < p2s:
            raise ValueError("data_end_date must be >= pp_v2_window_start")
        ris = _parse_iso(self.railgun_internal_start)
        rie = _parse_iso(self.railgun_internal_end_month)
        if ris > rie:
            raise ValueError("railgun_internal_start must be <= railgun_internal_end_month")

    @classmethod
    def from_data(cls, data: dict[str, Any], overrides: dict[str, Any] | None = None) -> "ModelLevers":
        params = dict(data["defaults"])
        if overrides:
            for k, v in overrides.items():
                if k in cls.__dataclass_fields__:
                    params[k] = v
        return cls(**params)


def load_data(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else Path(__file__).resolve().parent / "data.json"
    return json.loads(target.read_text(encoding="utf-8"))


def compute_enriched_series(data: dict[str, Any], railgun_fee_bps: float) -> dict[str, Any]:
    """Compute derived columns on the monthly/weekly data sheets (exact sheet formulas)."""
    rg_rows = []
    for r in data["railgun_monthly"]:
        total_fees = r["shield_fees_usd"] + r["unshield_fees_usd"]
        edge_vol = r["shield_volume_usd"] + r["unshield_volume_usd"]
        edge_check = edge_vol * railgun_fee_bps / 10_000.0
        entry_exit = total_fees - r["round_trip_fees_usd"]
        ann_take = (total_fees * 12.0 / r["avg_tvl_usd"]) if r["avg_tvl_usd"] > 0 else None
        rg_rows.append(
            {
                **r,
                "total_protocol_fees_usd": total_fees,
                "edge_volume_usd": edge_vol,
                "edge_volume_x_fee_rate_usd": edge_check,
                "entry_exit_fees_usd": entry_exit,
                "annualised_take_rate": ann_take,
            }
        )

    p1_rows = []
    for r in data["pp_v1_monthly"]:
        ann_take = (r["vetting_fees_usd"] * 12.0 / r["avg_tvl_usd"]) if r["avg_tvl_usd"] > 0 else None
        p1_rows.append({**r, "annualised_take_rate": ann_take})

    wrappers = []
    for w in data["pp_v2_wrappers"]:
        tvl_usd = w["tvl_units"] * w["price_usd"]
        yield_fee_usd = w["fees_owed_plus_claimed_units"] * w["price_usd"]
        gross_yield_usd = yield_fee_usd / (w["fee_bps"] / 10_000.0) if w["fee_bps"] > 0 else 0.0
        user_yield_usd = gross_yield_usd - yield_fee_usd
        wrappers.append(
            {
                **w,
                "tvl_usd": tvl_usd,
                "protocol_yield_fee_usd": yield_fee_usd,
                "gross_aave_yield_usd": gross_yield_usd,
                "yield_to_users_usd": user_yield_usd,
            }
        )

    wrapper_totals = {
        "tvl_usd": sum(w["tvl_usd"] for w in wrappers),
        "protocol_yield_fee_usd": sum(w["protocol_yield_fee_usd"] for w in wrappers),
        "gross_aave_yield_usd": sum(w["gross_aave_yield_usd"] for w in wrappers),
        "yield_to_users_usd": sum(w["yield_to_users_usd"] for w in wrappers),
    }

    return {
        "railgun_monthly": rg_rows,
        "pp_v1_monthly": p1_rows,
        "pp_v2_weekly": list(data["pp_v2_weekly"]),
        "pp_v2_wrappers": wrappers,
        "pp_v2_wrapper_totals": wrapper_totals,
        "aave_rates": list(data["aave_rates"]),
    }


def compute_baselines(enriched: dict[str, Any], levers: ModelLevers) -> dict[str, Any]:
    """Compute the Baselines tab (Railgun, PP v1, PP v2)."""
    days_in_window = (_parse_iso(levers.data_end_date) - _parse_iso(levers.window_start)).days + 1
    pp2_days = (_parse_iso(levers.data_end_date) - _parse_iso(levers.pp_v2_window_start)).days + 1
    months_in_window = days_in_window / 30.4
    pp2_months = pp2_days / 30.4

    # --- Railgun ---
    rg_win = [
        r
        for r in enriched["railgun_monthly"]
        if levers.window_start <= r["month"] <= levers.window_end_month
    ]
    rg_int = [
        r
        for r in enriched["railgun_monthly"]
        if levers.railgun_internal_start <= r["month"] <= levers.railgun_internal_end_month
    ]

    rg_tvl = _mean([r["avg_tvl_usd"] for r in rg_win])
    rg_inflow = sum(r["shield_volume_usd"] for r in rg_win) - sum(
        r["round_trip_shield_volume_usd"] for r in rg_win
    )
    rg_outflow = sum(r["unshield_volume_usd"] for r in rg_win) - sum(
        r["round_trip_unshield_volume_usd"] for r in rg_win
    )
    rg_turnover = _safe_div(rg_inflow * 365.0 / days_in_window, rg_tvl) or 0.0
    rg_rev = sum(r["total_protocol_fees_usd"] for r in rg_win)
    rg_entry_exit = sum(r["entry_exit_fees_usd"] for r in rg_win)
    rg_rt_fees = sum(r["round_trip_fees_usd"] for r in rg_win)
    rg_ann_rev = rg_rev * 365.0 / days_in_window
    rg_take = _safe_div(rg_ann_rev, rg_tvl) or 0.0
    rg_bps_inflow = (_safe_div(rg_rev, rg_inflow) or 0.0) * 10_000.0
    rg_days_pool = _safe_div(rg_tvl, rg_outflow / days_in_window) or 0.0
    rg_inflow_txs_mo = sum(r["shields"] for r in rg_win) / months_in_window
    rg_edge_txs_mo = (
        sum(r["shields"] for r in rg_win) + sum(r["unshields"] for r in rg_win)
    ) / months_in_window

    rg_int_vals = [
        r["private_internal_txs"]
        for r in rg_int
        if r["private_internal_txs"] is not None
    ]
    rg_int_txs_mo = _mean(rg_int_vals)
    rg_int_avg_tvl = _mean([r["avg_tvl_usd"] for r in rg_int])
    rg_int_avg_shields = _mean([r["shields"] for r in rg_int])
    rg_int_per_1m = _safe_div(rg_int_txs_mo, rg_int_avg_tvl / 1e6) or 0.0
    rg_edge_per_1m = _safe_div(rg_edge_txs_mo, rg_tvl / 1e6) or 0.0
    rg_int_per_inflow = _safe_div(rg_int_txs_mo, rg_int_avg_shields) or 0.0
    rg_rt_mult = (
        _safe_div(sum(r["round_trip_volume_usd"] for r in rg_win) * 365.0 / days_in_window, rg_tvl)
        or 0.0
    )

    railgun = {
        "name": "Railgun",
        "fee_model": f"{levers.railgun_protocol_fee_bps:g} bps in + {levers.railgun_protocol_fee_bps:g} bps out; internal free",
        "avg_tvl_usd": rg_tvl,
        "inflow_volume_usd": rg_inflow,
        "outflow_volume_usd": rg_outflow,
        "annual_inflow_turnover": rg_turnover,
        "protocol_revenue_usd": rg_rev,
        "entry_exit_fees_usd": rg_entry_exit,
        "round_trip_fees_usd": rg_rt_fees,
        "yield_fee_usd": 0.0,
        "annualised_revenue_usd": rg_ann_rev,
        "take_rate_on_tvl": rg_take,
        "revenue_per_inflow_bps": rg_bps_inflow,
        "relayer_fees_usd": None,
        "relayed_txs": None,
        "avg_relayer_fee_per_tx_usd": None,
        "avg_days_in_pool": rg_days_pool,
        "inflow_txs_per_month": rg_inflow_txs_mo,
        "edge_txs_per_month": rg_edge_txs_mo,
        "private_internal_txs_per_month": rg_int_txs_mo,
        "private_internal_txs_per_1m_tvl_month": rg_int_per_1m,
        "edge_txs_per_1m_tvl_month": rg_edge_per_1m,
        "internal_txs_per_inflow_tx": rg_int_per_inflow,
        "round_trip_volume_multiple_annual": rg_rt_mult,
        "operator_income_annualised_usd": rg_ann_rev,
    }

    # --- PP v1 ---
    p1_win = [
        r
        for r in enriched["pp_v1_monthly"]
        if levers.window_start <= r["month"] <= levers.window_end_month
    ]
    p1_tvl = _mean([r["avg_tvl_usd"] for r in p1_win])
    p1_inflow = sum(r["deposit_volume_usd"] for r in p1_win)
    p1_outflow = sum(r["withdrawal_volume_usd"] for r in p1_win) + sum(
        r["ragequit_volume_usd"] for r in p1_win
    )
    p1_turnover = _safe_div(p1_inflow * 365.0 / days_in_window, p1_tvl) or 0.0
    p1_rev = sum(r["vetting_fees_usd"] for r in p1_win)
    p1_ann_rev = p1_rev * 365.0 / days_in_window
    p1_take = _safe_div(p1_ann_rev, p1_tvl) or 0.0
    p1_bps_inflow = (_safe_div(p1_rev, p1_inflow) or 0.0) * 10_000.0
    p1_relayer = sum(r["relayer_fees_usd"] for r in p1_win)
    p1_relayed = sum(r["relayed_withdrawals"] for r in p1_win)
    p1_avg_relayer = _safe_div(p1_relayer, p1_relayed)
    p1_days_pool = _safe_div(p1_tvl, p1_outflow / days_in_window) or 0.0
    p1_inflow_txs_mo = sum(r["deposits"] for r in p1_win) / months_in_window
    p1_edge_txs_mo = (
        sum(r["deposits"] for r in p1_win)
        + sum(r["withdrawals"] for r in p1_win)
        + sum(r["ragequits"] for r in p1_win)
    ) / months_in_window
    p1_edge_per_1m = _safe_div(p1_edge_txs_mo, p1_tvl / 1e6) or 0.0
    p1_op_inc = p1_ann_rev + p1_relayer * 365.0 / days_in_window

    pp_v1 = {
        "name": "PP v1",
        "fee_model": "Vetting fee on deposit (0-50 bps by asset); relayer fee on exit",
        "avg_tvl_usd": p1_tvl,
        "inflow_volume_usd": p1_inflow,
        "outflow_volume_usd": p1_outflow,
        "annual_inflow_turnover": p1_turnover,
        "protocol_revenue_usd": p1_rev,
        "entry_exit_fees_usd": p1_rev,
        "round_trip_fees_usd": 0.0,
        "yield_fee_usd": 0.0,
        "annualised_revenue_usd": p1_ann_rev,
        "take_rate_on_tvl": p1_take,
        "revenue_per_inflow_bps": p1_bps_inflow,
        "relayer_fees_usd": p1_relayer,
        "relayed_txs": p1_relayed,
        "avg_relayer_fee_per_tx_usd": p1_avg_relayer,
        "avg_days_in_pool": p1_days_pool,
        "inflow_txs_per_month": p1_inflow_txs_mo,
        "edge_txs_per_month": p1_edge_txs_mo,
        "private_internal_txs_per_month": 0.0,
        "private_internal_txs_per_1m_tvl_month": 0.0,
        "edge_txs_per_1m_tvl_month": p1_edge_per_1m,
        "internal_txs_per_inflow_tx": 0.0,
        "round_trip_volume_multiple_annual": 0.0,
        "operator_income_annualised_usd": p1_op_inc,
    }

    # --- PP v2 ---
    p2_win = [r for r in enriched["pp_v2_weekly"] if r["week"] >= levers.pp_v2_window_start]
    p2_tvl = _mean([r["avg_tvl_usd"] for r in p2_win])
    p2_inflow = sum(r["deposit_volume_usd"] for r in p2_win) - sum(
        r["round_trip_volume_usd"] for r in p2_win
    )
    p2_outflow = (
        sum(r["withdrawal_volume_usd"] for r in p2_win)
        - sum(r["round_trip_volume_usd"] for r in p2_win)
        + sum(r["ragequit_volume_usd"] for r in p2_win)
    )
    p2_turnover = _safe_div(p2_inflow * 365.0 / pp2_days, p2_tvl) or 0.0
    p2_vetting = sum(r["vetting_fees_usd"] for r in p2_win)
    p2_yield_fee = enriched["pp_v2_wrapper_totals"]["protocol_yield_fee_usd"]
    p2_rev = p2_vetting + p2_yield_fee
    p2_ann_rev = p2_rev * 365.0 / pp2_days
    p2_take = _safe_div(p2_ann_rev, p2_tvl) or 0.0
    p2_bps_inflow = (_safe_div(p2_rev, p2_inflow) or 0.0) * 10_000.0
    p2_relayer = sum(r["relayer_fees_usd"] for r in p2_win)
    p2_relayed = sum(r["relayed_txs"] for r in p2_win)
    p2_avg_relayer = _safe_div(p2_relayer, p2_relayed)
    p2_days_pool = _safe_div(p2_tvl, p2_outflow / pp2_days) or 0.0
    p2_inflow_txs_mo = sum(r["deposits"] for r in p2_win) / pp2_months
    p2_edge_txs_mo = (
        sum(r["deposits"] for r in p2_win)
        + sum(r["withdrawals"] for r in p2_win)
        + sum(r["ragequits"] for r in p2_win)
    ) / pp2_months
    p2_int_txs_mo = sum(r["private_internal_txs"] for r in p2_win) / pp2_months
    p2_int_per_1m = _safe_div(p2_int_txs_mo, p2_tvl / 1e6) or 0.0
    p2_edge_per_1m = _safe_div(p2_edge_txs_mo, p2_tvl / 1e6) or 0.0
    p2_int_per_inflow = _safe_div(p2_int_txs_mo, p2_inflow_txs_mo) or 0.0
    p2_rt_mult = (
        _safe_div(
            sum(r["round_trip_volume_usd"] for r in p2_win) * 2.0 * 365.0 / pp2_days,
            p2_tvl,
        )
        or 0.0
    )
    p2_op_inc = p2_ann_rev + p2_relayer * 365.0 / pp2_days

    pp_v2 = {
        "name": "PP v2",
        "fee_model": "0 bps entry; 20% of Aave yield; relayer fees",
        "avg_tvl_usd": p2_tvl,
        "inflow_volume_usd": p2_inflow,
        "outflow_volume_usd": p2_outflow,
        "annual_inflow_turnover": p2_turnover,
        "protocol_revenue_usd": p2_rev,
        "entry_exit_fees_usd": p2_vetting,
        "round_trip_fees_usd": 0.0,
        "yield_fee_usd": p2_yield_fee,
        "annualised_revenue_usd": p2_ann_rev,
        "take_rate_on_tvl": p2_take,
        "revenue_per_inflow_bps": p2_bps_inflow,
        "relayer_fees_usd": p2_relayer,
        "relayed_txs": p2_relayed,
        "avg_relayer_fee_per_tx_usd": p2_avg_relayer,
        "avg_days_in_pool": p2_days_pool,
        "inflow_txs_per_month": p2_inflow_txs_mo,
        "edge_txs_per_month": p2_edge_txs_mo,
        "private_internal_txs_per_month": p2_int_txs_mo,
        "private_internal_txs_per_1m_tvl_month": p2_int_per_1m,
        "edge_txs_per_1m_tvl_month": p2_edge_per_1m,
        "internal_txs_per_inflow_tx": p2_int_per_inflow,
        "round_trip_volume_multiple_annual": p2_rt_mult,
        "operator_income_annualised_usd": p2_op_inc,
    }

    return {
        "days_in_window": days_in_window,
        "pp_v2_days_in_window": pp2_days,
        "railgun": railgun,
        "pp_v1": pp_v1,
        "pp_v2": pp_v2,
    }


def _profile_metrics(
    profile_id: int, baselines: dict[str, Any], levers: ModelLevers
) -> tuple[float, float, float]:
    """Return (turnover, internal_txs_per_1m_mo, edge_txs_per_1m_mo) for profile 1..4."""
    if profile_id == 1:
        b = baselines["railgun"]
        return (
            b["annual_inflow_turnover"],
            b["private_internal_txs_per_1m_tvl_month"],
            b["edge_txs_per_1m_tvl_month"],
        )
    if profile_id == 2:
        b = baselines["pp_v1"]
        return (
            b["annual_inflow_turnover"],
            b["private_internal_txs_per_1m_tvl_month"],
            b["edge_txs_per_1m_tvl_month"],
        )
    if profile_id == 3:
        b = baselines["pp_v2"]
        return (
            b["annual_inflow_turnover"],
            b["private_internal_txs_per_1m_tvl_month"],
            b["edge_txs_per_1m_tvl_month"],
        )
    return (
        levers.custom_inflow_turnover,
        levers.custom_internal_txs_per_1m_month,
        levers.custom_edge_txs_per_1m_month,
    )


def _scenario_totals_for_tvl(
    tvl: float,
    turnover: float,
    int_per_1m: float,
    aave_apy: float,
    levers: ModelLevers,
) -> dict[str, dict[str, float]]:
    inflow = tvl * turnover
    ann_int_txs = (tvl / 1e6) * int_per_1m * 12.0
    gross_yield = tvl * aave_apy

    s1_edge = inflow * levers.s1_shield_fee_bps / 10_000.0
    s1_yield = gross_yield * levers.yield_opt_in_share * levers.s1_s2_yield_fee

    s2_int = ann_int_txs * levers.s2_internal_tx_fee_usd
    s2_yield = s1_yield

    s3_yield = gross_yield * levers.s3_s4_aave_deploy_share * levers.s3_yield_take

    s4_edge = inflow * levers.s4_edge_fee_bps / 10_000.0
    s4_int = ann_int_txs * levers.s4_internal_tx_fee_usd
    s4_yield = gross_yield * levers.s3_s4_aave_deploy_share * levers.s4_yield_take

    return {
        "S1": {
            "edge_usd": s1_edge,
            "internal_usd": 0.0,
            "yield_usd": s1_yield,
            "total_usd": s1_edge + s1_yield,
        },
        "S2": {
            "edge_usd": 0.0,
            "internal_usd": s2_int,
            "yield_usd": s2_yield,
            "total_usd": s2_int + s2_yield,
        },
        "S3": {
            "edge_usd": 0.0,
            "internal_usd": 0.0,
            "yield_usd": s3_yield,
            "total_usd": s3_yield,
        },
        "S4": {
            "edge_usd": s4_edge,
            "internal_usd": s4_int,
            "yield_usd": s4_yield,
            "total_usd": s4_edge + s4_int + s4_yield,
        },
    }


def compute_armada_model(
    data: dict[str, Any], baselines: dict[str, Any], levers: ModelLevers
) -> dict[str, Any]:
    """Compute the Armada model tab (scenarios, breakevens, TVL grid, profile matrix)."""
    aave_apy = (
        levers.aave_usdc_apy
        if levers.aave_usdc_apy is not None
        else data["aave_rates"][-1]["usdc_apy"]
    )
    turnover, int_per_1m, edge_per_1m = _profile_metrics(
        levers.activity_profile, baselines, levers
    )

    tvl = levers.model_tvl_usd
    annual_inflow = tvl * turnover
    annual_int_txs = (tvl / 1e6) * int_per_1m * 12.0
    annual_edge_txs = (tvl / 1e6) * edge_per_1m * 12.0
    gross_yield = tvl * aave_apy

    raw = _scenario_totals_for_tvl(tvl, turnover, int_per_1m, aave_apy, levers)
    s1_total = raw["S1"]["total_usd"]

    descriptions = {
        "S1": (
            "S1 Current: 50 bps on shield + 15% of opted-in yield",
            "Today's FEE_STRUCTURE.md at 50 bps; integrators past $250k drop Armada's take to 40 bps.",
        ),
        "S2": (
            "S2 Free edges: flat fee per private internal tx",
            "Shield/unshield free, keep the 15% yield fee.",
        ),
        "S3": (
            "S3 Free to the user: keep a share of all yield (PP v2)",
            "No fees anywhere; the pool's USDC earns Aave yield and Armada keeps a slice.",
        ),
        "S4": (
            "S4 Hybrid: small edge fee + small internal fee + yield",
            "Lower everything, stack three thin sources.",
        ),
    }

    scenarios = []
    for code in ("S1", "S2", "S3", "S4"):
        sc = raw[code]
        per_month = sc["total_usd"] / 12.0
        months_to_wd = _safe_div(levers.wind_down_threshold_usd, per_month)
        vs_current = _safe_div(sc["total_usd"], s1_total)
        label, note = descriptions[code]
        scenarios.append(
            {
                "code": code,
                "label": label,
                "note": note,
                "edge_usd": sc["edge_usd"],
                "internal_usd": sc["internal_usd"],
                "yield_usd": sc["yield_usd"],
                "total_usd": sc["total_usd"],
                "per_month_usd": per_month,
                "months_to_threshold": months_to_wd,
                "vs_current": vs_current,
            }
        )

    # Breakevens
    s2_yield = raw["S2"]["yield_usd"]
    be_internal_fee = _safe_div(s1_total - s2_yield, annual_int_txs)
    be_yield_take = _safe_div(s1_total, gross_yield)
    be_internal_rate = _safe_div(
        s1_total - s2_yield,
        levers.s2_internal_tx_fee_usd * 12.0 * (tvl / 1e6),
    )

    # TVL sensitivity grid
    tvl_grid = []
    for grid_tvl in data["tvl_sensitivity_grid_usd"]:
        g = _scenario_totals_for_tvl(grid_tvl, turnover, int_per_1m, aave_apy, levers)
        tvl_grid.append(
            {
                "tvl_usd": grid_tvl,
                "S1": g["S1"]["total_usd"],
                "S2": g["S2"]["total_usd"],
                "S3": g["S3"]["total_usd"],
                "S4": g["S4"]["total_usd"],
            }
        )

    # Cross-profile comparison at model TVL
    profile_matrix = []
    profile_results: dict[int, dict[str, dict[str, float]]] = {}
    for pid in (1, 2, 3, 4):
        p_turn, p_int, _ = _profile_metrics(pid, baselines, levers)
        profile_results[pid] = _scenario_totals_for_tvl(tvl, p_turn, p_int, aave_apy, levers)
    for code in ("S1", "S2", "S3", "S4"):
        profile_matrix.append(
            {
                "code": code,
                "label": descriptions[code][0].split(":")[0],
                "Railgun": profile_results[1][code]["total_usd"],
                "PP v1": profile_results[2][code]["total_usd"],
                "PP v2": profile_results[3][code]["total_usd"],
                "Custom": profile_results[4][code]["total_usd"],
            }
        )

    return {
        "profile_id": levers.activity_profile,
        "profile_name": PROFILE_LABELS[levers.activity_profile],
        "aave_usdc_apy": aave_apy,
        "annual_inflow_turnover": turnover,
        "private_internal_txs_per_1m_month": int_per_1m,
        "edge_txs_per_1m_month": edge_per_1m,
        "annual_inflow_volume_usd": annual_inflow,
        "annual_private_internal_txs": annual_int_txs,
        "annual_edge_txs": annual_edge_txs,
        "gross_aave_yield_usd": gross_yield,
        "scenarios": scenarios,
        "breakevens": {
            "internal_tx_fee_usd": be_internal_fee,
            "yield_take_full_tvl": be_yield_take,
            "internal_txs_per_1m_month": be_internal_rate,
        },
        "tvl_grid": tvl_grid,
        "profile_matrix": profile_matrix,
    }


def compute_ideas(
    data: dict[str, Any], armada: dict[str, Any], levers: ModelLevers
) -> list[dict[str, Any]]:
    """Compute the Ideas tab revenue at model TVL and clean ranking."""
    tvl = levers.model_tvl_usd
    apy = armada["aave_usdc_apy"]
    ann_inflow = armada["annual_inflow_volume_usd"]
    ann_int = armada["annual_private_internal_txs"]
    ann_edge = armada["annual_edge_txs"]

    rows = []
    for item in data["ideas"]:
        key = item["key"]
        ov = levers.idea_overrides.get(key, {})
        v1 = float(ov["v1"]) if "v1" in ov else item["default_value_1"]
        if key in ("deposit_volume_discount", "progressive_deposit_fee"):
            v2 = ann_inflow
        else:
            v2 = float(ov["v2"]) if "v2" in ov else item["default_value_2"]

        if key == "float_yield_split":
            rev = tvl * apy * v1 * v2
        elif key == "keep_idle_float":
            rev = tvl * v1 * apy * v2
        elif key == "integrator_licence_tiers":
            rev = v1 * v2 * 12.0
        elif key == "rebates_for_tvl":
            rev = tvl * v2 * apy * (levers.s3_yield_take - v1)
        elif key == "business_payouts":
            rev = v1 * v2 / 10_000.0 * 12.0
        elif key == "relayer_margin":
            rev = (ann_int + ann_edge) * v1 * v2
        elif key == "private_order_flow_rebates":
            rev = tvl * v1 * v2 / 10_000.0
        elif key == "disclosure_audit_product":
            rev = v1 * v2
        elif key == "spoke_deployment_deals":
            rev = v1 * v2
        elif key == "free_allowance_10k":
            rev = ann_inflow * v1 * v2 / 10_000.0
        elif key == "deposit_volume_discount":
            rev = v1 * v2 / 10_000.0
        elif key == "progressive_deposit_fee":
            rev = v1 * v2 / 10_000.0
        else:
            raise ValueError(f"Unknown idea key: {key}")

        rows.append(
            {
                **item,
                "value_1": v1,
                "value_2": v2,
                "revenue_usd": rev,
            }
        )

    # Clean rank across all 12 ideas (fixes stale row ref in original sheet rows 15-16)
    sorted_revs = sorted([r["revenue_usd"] for r in rows], reverse=True)
    for r in rows:
        r["rank"] = sorted_revs.index(r["revenue_usd"]) + 1
    return rows


def compute_dwell(
    enriched: dict[str, Any],
    baselines: dict[str, Any],
    armada: dict[str, Any],
    levers: ModelLevers,
) -> dict[str, Any]:
    """Compute the Dwell & yield tab."""
    apy = armada["aave_usdc_apy"]
    pp2_fee_share = (
        enriched["pp_v2_wrappers"][0]["fee_bps"] / 10_000.0
        if enriched["pp_v2_wrappers"]
        else 0.20
    )

    def _col(name: str, tvl: float, avg_days: float, proto_share: float, edge_fee_per_1k: float) -> dict[str, Any]:
        yield_1k = 1000.0 * apy * avg_days / 365.0
        user_keeps = yield_1k * (1.0 - proto_share)
        proto_earns = yield_1k * proto_share
        days_to_cover = _safe_div(edge_fee_per_1k, 1000.0 * apy / 365.0) if apy > 0 else None
        return {
            "name": name,
            "avg_tvl_usd": tvl,
            "avg_days_in_pool": avg_days,
            "aave_usdc_apy": apy,
            "yield_per_1k_usd": yield_1k,
            "protocol_yield_share": proto_share,
            "user_keeps_per_1k_usd": user_keeps,
            "protocol_earns_per_1k_usd": proto_earns,
            "edge_fee_per_1k_usd": edge_fee_per_1k,
            "edge_fee_days_of_yield": days_to_cover,
        }

    armada_days = _safe_div(365.0, armada["annual_inflow_turnover"]) or 0.0
    cols = [
        _col(
            "Railgun",
            baselines["railgun"]["avg_tvl_usd"],
            baselines["railgun"]["avg_days_in_pool"],
            0.0,
            1000.0 * 2.0 * levers.railgun_protocol_fee_bps / 10_000.0,
        ),
        _col(
            "PP v1",
            baselines["pp_v1"]["avg_tvl_usd"],
            baselines["pp_v1"]["avg_days_in_pool"],
            0.0,
            1000.0 * 0.005,
        ),
        _col(
            "PP v2",
            baselines["pp_v2"]["avg_tvl_usd"],
            baselines["pp_v2"]["avg_days_in_pool"],
            pp2_fee_share,
            0.0,
        ),
        _col(
            "Armada (model)",
            levers.model_tvl_usd,
            armada_days,
            levers.s1_s2_yield_fee,
            1000.0 * levers.s1_shield_fee_bps / 10_000.0,
        ),
    ]

    totals = enriched["pp_v2_wrapper_totals"]
    pp2_all_relayer = sum(r["relayer_fees_usd"] for r in enriched["pp_v2_weekly"])
    return {
        "columns": cols,
        "pp_v2_actuals": {
            "gross_aave_yield_usd": totals["gross_aave_yield_usd"],
            "paid_to_users_usd": totals["yield_to_users_usd"],
            "kept_by_0xbow_usd": totals["protocol_yield_fee_usd"],
            "relayer_fees_usd": pp2_all_relayer,
        },
    }


def evaluate(data: dict[str, Any], levers: ModelLevers | None = None) -> dict[str, Any]:
    """Evaluate the full Armada fee model from data + levers."""
    active_levers = levers if levers is not None else ModelLevers.from_data(data)
    enriched = compute_enriched_series(data, active_levers.railgun_protocol_fee_bps)
    baselines = compute_baselines(enriched, active_levers)
    armada = compute_armada_model(data, baselines, active_levers)
    ideas = compute_ideas(data, armada, active_levers)
    dwell = compute_dwell(enriched, baselines, armada, active_levers)
    return {
        "levers": asdict(active_levers),
        "baselines": baselines,
        "armada": armada,
        "ideas": ideas,
        "dwell": dwell,
        "series": enriched,
    }


def evaluate_json(data_json: str, overrides_json: str = "{}") -> str:
    """JSON entrypoint used by Pyodide in the browser SPA."""
    data = json.loads(data_json)
    overrides = json.loads(overrides_json) if overrides_json else {}
    levers = ModelLevers.from_data(data, overrides)
    return json.dumps(evaluate(data, levers))


def verify_against_sheet(data: dict[str, Any], rtol: float = 1e-6) -> list[str]:
    """Assert default evaluation matches every cached formula value in the Google Sheet."""
    res = evaluate(data)
    ref = data["reference_checks"]
    errors: list[str] = []

    def check(label: str, got: float | None, expected: float | None) -> None:
        if expected is None:
            return
        if got is None:
            errors.append(f"{label}: got None, expected {expected}")
            return
        denom = max(abs(expected), 1e-12)
        if abs(got - expected) / denom > rtol:
            errors.append(f"{label}: got {got:.10g}, expected {expected:.10g}")

    check("baselines.days_in_window", res["baselines"]["days_in_window"], ref["baselines"]["days_in_window"])
    check("baselines.pp_v2_days_in_window", res["baselines"]["pp_v2_days_in_window"], ref["baselines"]["pp_v2_days_in_window"])
    for proto in ("railgun", "pp_v1", "pp_v2"):
        for k, expected in ref["baselines"][proto].items():
            check(f"baselines.{proto}.{k}", res["baselines"][proto][k], expected)

    sc_map = {s["code"]: s["total_usd"] for s in res["armada"]["scenarios"]}
    for code in ("S1", "S2", "S3", "S4"):
        check(f"armada.{code}", sc_map[code], ref["armada_scenarios"][code])
    check(
        "armada.breakeven_internal_tx_fee_usd",
        res["armada"]["breakevens"]["internal_tx_fee_usd"],
        ref["armada_scenarios"]["breakeven_internal_tx_fee_usd"],
    )
    check(
        "armada.breakeven_yield_take",
        res["armada"]["breakevens"]["yield_take_full_tvl"],
        ref["armada_scenarios"]["breakeven_yield_take"],
    )
    check(
        "armada.breakeven_internal_txs_per_1m_month",
        res["armada"]["breakevens"]["internal_txs_per_1m_month"],
        ref["armada_scenarios"]["breakeven_internal_txs_per_1m_month"],
    )

    idea_map = {r["key"]: r["revenue_usd"] for r in res["ideas"]}
    for key, expected in ref["ideas_revenue_usd"].items():
        check(f"ideas.{key}", idea_map[key], expected)

    dwell_map = {c["name"]: c for c in res["dwell"]["columns"]}
    check("dwell.railgun_yield_per_1k", dwell_map["Railgun"]["yield_per_1k_usd"], ref["dwell"]["railgun_yield_per_1k"])
    check("dwell.pp_v1_yield_per_1k", dwell_map["PP v1"]["yield_per_1k_usd"], ref["dwell"]["pp_v1_yield_per_1k"])
    check("dwell.pp_v2_yield_per_1k", dwell_map["PP v2"]["yield_per_1k_usd"], ref["dwell"]["pp_v2_yield_per_1k"])
    check("dwell.armada_yield_per_1k", dwell_map["Armada (model)"]["yield_per_1k_usd"], ref["dwell"]["armada_yield_per_1k"])
    check("dwell.armada_edge_fee_days_of_yield", dwell_map["Armada (model)"]["edge_fee_days_of_yield"], ref["dwell"]["armada_edge_fee_days_of_yield"])
    check("dwell.pp_v2_gross_aave_yield_usd", res["dwell"]["pp_v2_actuals"]["gross_aave_yield_usd"], ref["dwell"]["pp_v2_gross_aave_yield_usd"])
    check("dwell.pp_v2_paid_to_users_usd", res["dwell"]["pp_v2_actuals"]["paid_to_users_usd"], ref["dwell"]["pp_v2_paid_to_users_usd"])
    check("dwell.pp_v2_kept_by_0xbow_usd", res["dwell"]["pp_v2_actuals"]["kept_by_0xbow_usd"], ref["dwell"]["pp_v2_kept_by_0xbow_usd"])
    check("dwell.pp_v2_total_relayer_fees_usd", res["dwell"]["pp_v2_actuals"]["relayer_fees_usd"], ref["dwell"]["pp_v2_total_relayer_fees_usd"])

    return errors


if __name__ == "__main__":
    data = load_data()
    errs = verify_against_sheet(data)
    if errs:
        print("MISMATCHES:")
        for e in errs:
            print("  -", e)
        raise SystemExit(1)
    print("OK: model.py matches every cached formula value in the Google Sheet (rtol=1e-6).")
