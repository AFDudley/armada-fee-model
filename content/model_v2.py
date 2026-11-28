"""Armada v2 Fee Model — Segregated User Funds + Coupled Hub & Multi-Strategy Treasury.

Pure standard-library Python (zero third-party dependencies) so the exact same
authoritative model runs in CI tests, JupyterLab/Voilà, and Voici/JupyterLite Pyodide.

Structured around comparative earnings for:
  1. Shielded Users (Armada v2 vs. Railgun vs. Privacy Pools v2)
  2. Protocol Treasuries / Tokenholders (Armada Treasury vs. Railgun DAO/RAIL vs. PP v2)

Architectural invariants enforced by construction:
1. Strict balance-sheet segregation: User principal and user conservative yield
   (across both the shielded pool and Armada Nitro) are NEVER commingled with
   Armada Treasury / Hub funds.
2. Coupled Hub -> Treasury flows: All Hub fees (deposit fees, channel open/close
   fees, optional clearing spread, optional protocol yield take) flow straight
   into the Armada Treasury asset pool.
3. Multi-strategy Treasury deployment: Strategy weights are non-negative and sum
   to 1.0 (validated at the V2Levers boundary).
4. Treasury-funded user rebates: Rebates are paid strictly from the Treasury,
   capped at <= 100% of eligible user fees paid, and never draw from user funds.
5. Non-gameable fee schedules only: Upfront 50 bps deposit fee + split-proof
   channel fee options (gameable allowance/progressive bands are excluded).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

import model

RebateMode = Literal["yield_funded", "fixed_pct"]

GAMEABLE_IDEA_KEYS: frozenset[str] = frozenset(
    {"free_allowance_10k", "progressive_deposit_fee"}
)

CHANNEL_PRESETS: dict[str, tuple[str, float, float, float, float]] = {
    "free": ("A. Free channels ($0 / 0 bps)", 0.0, 0.0, 0.0, 0.0),
    "flat_gas": ("B. Flat gas recovery ($5 open + $5 close)", 0.0, 0.0, 5.0, 5.0),
    "small_bps": ("C. Small symmetric bps (5 + 5 bps)", 5.0, 5.0, 0.0, 0.0),
    "close_only": ("D. Close-only fee (0 open + 10 bps close)", 0.0, 10.0, 0.0, 0.0),
}


@dataclass(frozen=True)
class V2Levers:
    """Typed, validated levers for Armada v2."""

    # Scale & activity (anchored to baseline Railgun turnover by default)
    tvl_usd: float = 100_000_000.0
    annual_tvl_growth_pct: float = 0.0
    annual_inflow_turnover: float = 6.650756423  # Railgun 12m baseline
    avg_deposit_usd: float = 15_000.0

    # Upfront deposit fee (non-gameable, split-neutral)
    deposit_fee_bps: float = 50.0

    # User conservative Ethereum yield (Pool + Armada Nitro continuity)
    # App defaults to a very safe strategy (e.g. Lido ~3.0%); users may opt out to 0%.
    user_safe_apy: float = 0.030  # 3.0% Lido-like conservative ETH yield
    default_yield_adoption: float = 0.85  # 85% keep safe default; 15% choose no yield
    protocol_yield_take: float = 0.0  # 0% = users keep 100% of their conservative yield

    # Armada Nitro channel open / close fee design (all fees flow into Treasury)
    channel_open_fee_bps: float = 0.0
    channel_close_fee_bps: float = 0.0
    channel_open_fee_usd: float = 5.0
    channel_close_fee_usd: float = 5.0
    channel_cycles_per_deposit: float = 0.50
    nitro_collateral_share: float = 0.60
    hub_clearing_spread_bps: float = 0.0
    hub_clearing_volume_x_tvl: float = 2.0
    hub_gas_cost_per_cycle_usd: float = 8.0
    hub_fixed_ops_monthly_usd: float = 25_000.0

    # Coupled Armada Treasury multi-strategy asset pool
    initial_treasury_usd: float = 5_000_000.0
    strat_lido_weight: float = 0.40
    strat_lido_apy: float = 0.030
    strat_aave_weight: float = 0.40
    strat_aave_apy: float = 0.04044302593
    strat_hub_weight: float = 0.20
    strat_hub_apy: float = 0.070

    # User fee rebate policy (paid out by Treasury to depositing users)
    rebate_mode: RebateMode = "yield_funded"
    rebate_cap_pct: float = 1.0
    treasury_yield_to_rebates_pct: float = 0.80
    fixed_rebate_pct: float = 0.50
    rebate_eligible_only_default_yield: bool = True
    horizon_months: int = 36

    def __post_init__(self) -> None:
        if self.tvl_usd < 0:
            raise ValueError("tvl_usd must be non-negative")
        if self.annual_inflow_turnover < 0:
            raise ValueError("annual_inflow_turnover must be non-negative")
        if self.avg_deposit_usd <= 0:
            raise ValueError("avg_deposit_usd must be positive")
        if self.deposit_fee_bps < 0:
            raise ValueError("deposit_fee_bps must be non-negative")
        if not (0.0 <= self.default_yield_adoption <= 1.0):
            raise ValueError("default_yield_adoption must be in [0, 1]")
        if not (0.0 <= self.protocol_yield_take <= 1.0):
            raise ValueError("protocol_yield_take must be in [0, 1]")
        if not (0.0 <= self.nitro_collateral_share <= 1.0):
            raise ValueError("nitro_collateral_share must be in [0, 1]")
        if not (0.0 <= self.rebate_cap_pct <= 1.0):
            raise ValueError("rebate_cap_pct must be in [0, 1]")
        if not (0.0 <= self.treasury_yield_to_rebates_pct <= 1.0):
            raise ValueError("treasury_yield_to_rebates_pct must be in [0, 1]")
        if not (0.0 <= self.fixed_rebate_pct <= 1.0):
            raise ValueError("fixed_rebate_pct must be in [0, 1]")
        if self.rebate_mode not in ("yield_funded", "fixed_pct"):
            raise ValueError(f"Unsupported rebate_mode: {self.rebate_mode}")
        if self.initial_treasury_usd < 0:
            raise ValueError("initial_treasury_usd must be non-negative")
        if self.horizon_months < 1 or self.horizon_months > 120:
            raise ValueError("horizon_months must be between 1 and 120")
        weights = (self.strat_lido_weight, self.strat_aave_weight, self.strat_hub_weight)
        if any(w < 0 for w in weights):
            raise ValueError("Strategy weights must be non-negative")
        if abs(sum(weights) - 1.0) > 1e-6:
            raise ValueError(f"Strategy weights must sum to 1.0, got {sum(weights):.6f}")

    @property
    def blended_treasury_apy(self) -> float:
        return (
            self.strat_lido_weight * self.strat_lido_apy
            + self.strat_aave_weight * self.strat_aave_apy
            + self.strat_hub_weight * self.strat_hub_apy
        )


def _monthly_flows(tvl_usd: float, levers: V2Levers) -> dict[str, float]:
    """Compute monthly gross fee inflows, segregated user yield, and Hub costs."""
    monthly_inflow = tvl_usd * levers.annual_inflow_turnover / 12.0
    monthly_deposits = monthly_inflow / levers.avg_deposit_usd
    monthly_channels = monthly_deposits * levers.channel_cycles_per_deposit
    monthly_nitro_collateral = monthly_inflow * levers.nitro_collateral_share

    deposit_fees = monthly_inflow * (levers.deposit_fee_bps / 10_000.0)
    channel_bps_fees = monthly_nitro_collateral * (
        (levers.channel_open_fee_bps + levers.channel_close_fee_bps) / 10_000.0
    )
    channel_flat_fees = monthly_channels * (
        levers.channel_open_fee_usd + levers.channel_close_fee_usd
    )
    channel_fees = channel_bps_fees + channel_flat_fees

    hub_clearing_fees = (
        tvl_usd
        * (levers.hub_clearing_volume_x_tvl / 12.0)
        * (levers.hub_clearing_spread_bps / 10_000.0)
    )

    # Segregated user yield (strictly on user principal across Pool + Nitro)
    gross_user_yield = tvl_usd * levers.default_yield_adoption * (levers.user_safe_apy / 12.0)
    protocol_yield_take_usd = gross_user_yield * levers.protocol_yield_take
    net_user_yield = gross_user_yield - protocol_yield_take_usd

    hub_gas_cost = monthly_channels * levers.hub_gas_cost_per_cycle_usd
    hub_total_cost = hub_gas_cost + levers.hub_fixed_ops_monthly_usd

    total_fee_inflows = (
        deposit_fees + channel_fees + hub_clearing_fees + protocol_yield_take_usd
    )

    eligible_share = (
        levers.default_yield_adoption
        if levers.rebate_eligible_only_default_yield
        else 1.0
    )
    eligible_user_fees = (deposit_fees + channel_fees) * eligible_share

    return {
        "tvl_usd": tvl_usd,
        "monthly_inflow_usd": monthly_inflow,
        "monthly_deposits": monthly_deposits,
        "monthly_channels": monthly_channels,
        "deposit_fees_usd": deposit_fees,
        "channel_bps_fees_usd": channel_bps_fees,
        "channel_flat_fees_usd": channel_flat_fees,
        "channel_fees_usd": channel_fees,
        "hub_clearing_fees_usd": hub_clearing_fees,
        "protocol_yield_take_usd": protocol_yield_take_usd,
        "total_fee_inflows_usd": total_fee_inflows,
        "gross_user_yield_usd": gross_user_yield,
        "net_user_yield_usd": net_user_yield,
        "hub_gas_cost_usd": hub_gas_cost,
        "hub_total_cost_usd": hub_total_cost,
        "eligible_user_fees_usd": eligible_user_fees,
    }


def simulate_treasury(levers: V2Levers) -> list[dict[str, float]]:
    """Simulate month-by-month coupled Hub -> Treasury asset pool & user rebates."""
    blended_apy = levers.blended_treasury_apy
    monthly_growth = (1.0 + levers.annual_tvl_growth_pct / 100.0) ** (1.0 / 12.0) - 1.0

    treasury_bal = levers.initial_treasury_usd
    rows: list[dict[str, float]] = []

    for month in range(1, levers.horizon_months + 1):
        tvl_m = levers.tvl_usd * ((1.0 + monthly_growth) ** (month - 1))
        fl = _monthly_flows(tvl_m, levers)

        treasury_start = treasury_bal
        treasury_strategy_yield = treasury_start * (blended_apy / 12.0)
        max_rebate_cap = fl["eligible_user_fees_usd"] * levers.rebate_cap_pct

        if levers.rebate_mode == "yield_funded":
            available_yield_budget = treasury_strategy_yield * levers.treasury_yield_to_rebates_pct
            rebates_paid = min(max_rebate_cap, available_yield_budget)
        else:
            target_rebate = min(max_rebate_cap, fl["eligible_user_fees_usd"] * levers.fixed_rebate_pct)
            available_treasury = max(
                0.0,
                treasury_start
                + fl["total_fee_inflows_usd"]
                + treasury_strategy_yield
                - fl["hub_total_cost_usd"],
            )
            rebates_paid = min(target_rebate, available_treasury)

        net_treasury_delta = (
            fl["total_fee_inflows_usd"]
            + treasury_strategy_yield
            - fl["hub_total_cost_usd"]
            - rebates_paid
        )
        treasury_end = treasury_start + net_treasury_delta

        assert abs((treasury_end - treasury_start) - net_treasury_delta) < 1e-6
        assert rebates_paid <= max_rebate_cap + 1e-6

        rebate_coverage_pct = (
            rebates_paid / fl["eligible_user_fees_usd"]
            if fl["eligible_user_fees_usd"] > 0
            else 0.0
        )

        # User net aggregate monthly earnings = segregated user yield + rebates - user fees paid
        user_net_monthly = fl["net_user_yield_usd"] + rebates_paid - (
            fl["deposit_fees_usd"] + fl["channel_fees_usd"]
        )

        rows.append(
            {
                "month": float(month),
                **fl,
                "treasury_start_usd": treasury_start,
                "treasury_strategy_yield_usd": treasury_strategy_yield,
                "rebates_paid_usd": rebates_paid,
                "net_treasury_delta_usd": net_treasury_delta,
                "treasury_end_usd": treasury_end,
                "rebate_coverage_pct": rebate_coverage_pct,
                "user_net_monthly_usd": user_net_monthly,
            }
        )
        treasury_bal = treasury_end

    return rows


def peer_benchmarks(data: dict[str, Any], tvl_usd: float, aave_apy: float | None = None) -> dict[str, Any]:
    """Derive Railgun tokenholder and PP v2 protocol benchmarks directly from model.py."""
    base = model.evaluate(data)
    rg = base["baselines"]["railgun"]
    p2 = base["baselines"]["pp_v2"]
    wrappers = base["series"]["pp_v2_wrappers"]
    pp2_fee_share = (wrappers[0]["fee_bps"] / 10_000.0) if wrappers else 0.20
    apy = aave_apy if aave_apy is not None else base["armada"]["aave_usdc_apy"]

    # Railgun: 100% of protocol fees accrue to RAIL DAO / stakers; 0% native yield to users
    rg_take_rate = rg["take_rate_on_tvl"]  # ~3.32% of TVL
    rg_treasury_annual = tvl_usd * rg_take_rate
    rg_user_fees_annual = rg_treasury_annual
    rg_user_yield_annual = 0.0
    rg_user_net_annual = rg_user_yield_annual - rg_user_fees_annual

    # PP v2: 0 bps entry, 20% of Aave yield to 0xbow (claimableFees, no public token share today);
    # 80% of Aave yield to shielded users.
    pp2_gross_yield_annual = tvl_usd * apy
    pp2_treasury_annual = pp2_gross_yield_annual * pp2_fee_share
    pp2_user_yield_annual = pp2_gross_yield_annual * (1.0 - pp2_fee_share)
    pp2_user_net_annual = pp2_user_yield_annual  # 0 bps protocol entry/exit fee

    return {
        "tvl_usd": tvl_usd,
        "aave_apy": apy,
        "railgun": {
            "name": "Railgun (RAIL stakers / DAO)",
            "treasury_take_rate": rg_take_rate,
            "treasury_annual_usd": rg_treasury_annual,
            "user_fees_annual_usd": rg_user_fees_annual,
            "user_yield_annual_usd": rg_user_yield_annual,
            "user_rebates_annual_usd": 0.0,
            "user_net_annual_usd": rg_user_net_annual,
            "user_edge_fee_bps": 2.0 * base["levers"]["railgun_protocol_fee_bps"],
            "avg_days_in_pool": rg["avg_days_in_pool"],
        },
        "pp_v2": {
            "name": "Privacy Pools v2 (0xbow — no token share)",
            "treasury_take_rate": apy * pp2_fee_share,
            "realized_launch_take_rate": p2["take_rate_on_tvl"],
            "treasury_annual_usd": pp2_treasury_annual,
            "user_fees_annual_usd": 0.0,
            "user_yield_annual_usd": pp2_user_yield_annual,
            "user_rebates_annual_usd": 0.0,
            "user_net_annual_usd": pp2_user_net_annual,
            "user_edge_fee_bps": 0.0,
            "pp2_yield_take": pp2_fee_share,
            "avg_days_in_pool": p2["avg_days_in_pool"],
        },
    }


def comparative_dwell_curves(
    levers: V2Levers,
    peers: dict[str, Any],
    rebate_fraction_of_fees: float,
    days_grid: tuple[int, ...] = (1, 7, 14, 30, 45, 60, 90, 120, 180, 270, 365),
) -> dict[str, Any]:
    """Compare shielded user net return (bps) across dwell time for Armada v2, Railgun, and PP v2."""
    amt = levers.avg_deposit_usd
    dep_fee = amt * (levers.deposit_fee_bps / 10_000.0)
    ch_fee = (
        amt
        * levers.nitro_collateral_share
        * ((levers.channel_open_fee_bps + levers.channel_close_fee_bps) / 10_000.0)
        + levers.channel_cycles_per_deposit
        * (levers.channel_open_fee_usd + levers.channel_close_fee_usd)
    )
    gross_fees = dep_fee + ch_fee
    net_principal = amt - dep_fee
    rebate_usd = gross_fees * min(1.0, max(0.0, rebate_fraction_of_fees))
    net_fee_after_rebate = gross_fees - rebate_usd

    armada_user_apy = levers.user_safe_apy * (1.0 - levers.protocol_yield_take)
    pp2_user_apy = peers["aave_apy"] * (1.0 - peers["pp_v2"]["pp2_yield_take"])
    rg_fee_bps = peers["railgun"]["user_edge_fee_bps"]

    def _be_days(fee_usd: float) -> float | None:
        if armada_user_apy <= 0 or net_principal <= 0:
            return None
        return fee_usd / (net_principal * armada_user_apy / 365.0)

    points = []
    for d in days_grid:
        armada_y = net_principal * armada_user_apy * (d / 365.0)
        pp2_y_bps = pp2_user_apy * (d / 365.0) * 10_000.0
        points.append(
            {
                "days": d,
                "railgun_bps": -rg_fee_bps,
                "pp_v2_bps": pp2_y_bps,
                "armada_no_yield_bps": (-gross_fees / amt) * 10_000.0,
                "armada_safe_no_rebate_bps": ((armada_y - gross_fees) / amt) * 10_000.0,
                "armada_safe_with_rebate_bps": ((armada_y - net_fee_after_rebate) / amt) * 10_000.0,
            }
        )

    return {
        "gross_fees_bps": (gross_fees / amt) * 10_000.0,
        "net_fee_after_rebate_bps": (net_fee_after_rebate / amt) * 10_000.0,
        "breakeven_days_no_rebate": _be_days(gross_fees),
        "breakeven_days_with_rebate": _be_days(net_fee_after_rebate),
        "points": points,
    }


def compare_channel_fee_designs(
    data: dict[str, Any], levers: V2Levers, peers: dict[str, Any]
) -> list[dict[str, Any]]:
    """Q1: Compare Nitro channel open/close fee designs on Hub gas, User cost, and Treasury vs Railgun."""
    base_dict = asdict(levers)
    rg_ann = peers["railgun"]["treasury_annual_usd"]
    rows = []
    for _, (label, ob, cb, ou, cu) in CHANNEL_PRESETS.items():
        lv = V2Levers(
            **{
                **base_dict,
                "channel_open_fee_bps": ob,
                "channel_close_fee_bps": cb,
                "channel_open_fee_usd": ou,
                "channel_close_fee_usd": cu,
            }
        )
        sim = simulate_treasury(lv)
        yr1 = sim[:12]
        yr3 = sim[-12:]
        ch_yr1 = sum(r["channel_fees_usd"] for r in yr1)
        gas_yr1 = sum(r["hub_gas_cost_usd"] for r in yr1)
        net_tr_yr1 = sum(r["net_treasury_delta_usd"] for r in yr1)
        net_tr_yr3 = sum(r["net_treasury_delta_usd"] for r in yr3)
        dwell = comparative_dwell_curves(lv, peers, sim[-1]["rebate_coverage_pct"])
        rows.append(
            {
                "design": label,
                "channel_fees_yr1_usd": ch_yr1,
                "gas_coverage_x": (ch_yr1 / gas_yr1) if gas_yr1 > 0 else 0.0,
                "user_fee_bps": dwell["gross_fees_bps"],
                "breakeven_days": dwell["breakeven_days_with_rebate"],
                "armada_net_treasury_yr1_usd": net_tr_yr1,
                "armada_net_treasury_yr3_usd": net_tr_yr3,
                "yr3_vs_railgun_x": (net_tr_yr3 / rg_ann) if rg_ann > 0 else 0.0,
            }
        )
    return rows


def scale_and_apy_stress(
    data: dict[str, Any],
    levers: V2Levers,
    tvl_millions: tuple[float, ...] = (10.0, 50.0, 100.0, 500.0, 1000.0),
    apy_regimes: tuple[float, ...] = (0.02, 0.03, 0.04, 0.06),
) -> dict[str, Any]:
    """Q4: Stress-test Armada Net Treasury vs Railgun & PP v2 across TVL and Ethereum APY regimes."""
    base_dict = asdict(levers)
    matrix_rows = []
    take_rate_diff_grid: list[list[float]] = []

    for apy in apy_regimes:
        grid_row: list[float] = []
        for tvl_m in tvl_millions:
            tvl = tvl_m * 1e6
            # Scale initial treasury proportionally at small TVLs so $5M doesn't distort $10M TVL test
            init_tr = min(levers.initial_treasury_usd, tvl * 0.05)
            # Keep strategy spread above base safe APY intact
            spread_aave = max(0.0, levers.strat_aave_apy - levers.strat_lido_apy)
            spread_hub = max(0.0, levers.strat_hub_apy - levers.strat_lido_apy)
            lv = V2Levers(
                **{
                    **base_dict,
                    "tvl_usd": tvl,
                    "initial_treasury_usd": init_tr,
                    "user_safe_apy": apy,
                    "strat_lido_apy": apy,
                    "strat_aave_apy": apy + spread_aave,
                    "strat_hub_apy": apy + spread_hub,
                }
            )
            peers = peer_benchmarks(data, tvl, aave_apy=apy + spread_aave)
            sim = simulate_treasury(lv)
            yr1_net = sum(r["net_treasury_delta_usd"] for r in sim[:12])
            yr3_net = sum(r["net_treasury_delta_usd"] for r in sim[-12:])
            rg_ann = peers["railgun"]["treasury_annual_usd"]
            pp2_ann = peers["pp_v2"]["treasury_annual_usd"]

            armada_yr3_take = (yr3_net / tvl) * 100.0 if tvl > 0 else 0.0
            rg_take = peers["railgun"]["treasury_take_rate"] * 100.0
            grid_row.append(armada_yr3_take - rg_take)

            if abs(apy - 0.02) < 1e-6 or abs(apy - 0.04) < 1e-6:
                matrix_rows.append(
                    {
                        "tvl_m": tvl_m,
                        "apy_pct": apy * 100.0,
                        "armada_yr1_usd": yr1_net,
                        "armada_yr3_usd": yr3_net,
                        "railgun_yr_usd": rg_ann,
                        "pp_v2_yr_usd": pp2_ann,
                        "armada_yr3_vs_rg_x": (yr3_net / rg_ann) if rg_ann > 0 else 0.0,
                        "rebate_cov_m36_pct": sim[-1]["rebate_coverage_pct"] * 100.0,
                    }
                )
        take_rate_diff_grid.append(grid_row)

    return {
        "tvl_millions": list(tvl_millions),
        "apy_regimes_pct": [a * 100.0 for a in apy_regimes],
        "take_rate_diff_vs_railgun_pct": take_rate_diff_grid,
        "summary_rows": matrix_rows,
    }


def evaluate_comparative(data: dict[str, Any], levers: V2Levers | None = None) -> dict[str, Any]:
    """Full comparative evaluation: Armada v2 vs. Railgun vs. Privacy Pools v2."""
    lv = levers if levers is not None else V2Levers()
    peers = peer_benchmarks(data, lv.tvl_usd)
    sim = simulate_treasury(lv)
    yr1 = sim[: min(12, len(sim))]
    yr3 = sim[-min(12, len(sim)) :]

    armada_yr1_fees = sum(r["deposit_fees_usd"] + r["channel_fees_usd"] for r in yr1)
    armada_yr1_yield = sum(r["net_user_yield_usd"] for r in yr1)
    armada_yr1_rebates = sum(r["rebates_paid_usd"] for r in yr1)
    armada_yr1_user_net = armada_yr1_yield + armada_yr1_rebates - armada_yr1_fees
    armada_yr1_treasury_net = sum(r["net_treasury_delta_usd"] for r in yr1)

    armada_yr3_fees = sum(r["deposit_fees_usd"] + r["channel_fees_usd"] for r in yr3)
    armada_yr3_yield = sum(r["net_user_yield_usd"] for r in yr3)
    armada_yr3_rebates = sum(r["rebates_paid_usd"] for r in yr3)
    armada_yr3_user_net = armada_yr3_yield + armada_yr3_rebates - armada_yr3_fees
    armada_yr3_treasury_net = sum(r["net_treasury_delta_usd"] for r in yr3)

    # Master scorecard comparing Shielded Users & Treasuries side-by-side at same TVL
    rg = peers["railgun"]
    p2 = peers["pp_v2"]
    scorecard = [
        {
            "protocol": "Armada v2 (Year 1)",
            "user_fees_yr": armada_yr1_fees,
            "user_yield_yr": armada_yr1_yield,
            "user_rebates_yr": armada_yr1_rebates,
            "user_net_yr": armada_yr1_user_net,
            "treasury_net_yr": armada_yr1_treasury_net,
            "treasury_take_pct": (armada_yr1_treasury_net / lv.tvl_usd) * 100.0 if lv.tvl_usd > 0 else 0.0,
            "vs_railgun_treasury_x": (armada_yr1_treasury_net / rg["treasury_annual_usd"]) if rg["treasury_annual_usd"] > 0 else 0.0,
        },
        {
            "protocol": "Armada v2 (Year 3, compounded)",
            "user_fees_yr": armada_yr3_fees,
            "user_yield_yr": armada_yr3_yield,
            "user_rebates_yr": armada_yr3_rebates,
            "user_net_yr": armada_yr3_user_net,
            "treasury_net_yr": armada_yr3_treasury_net,
            "treasury_take_pct": (armada_yr3_treasury_net / lv.tvl_usd) * 100.0 if lv.tvl_usd > 0 else 0.0,
            "vs_railgun_treasury_x": (armada_yr3_treasury_net / rg["treasury_annual_usd"]) if rg["treasury_annual_usd"] > 0 else 0.0,
        },
        {
            "protocol": rg["name"],
            "user_fees_yr": rg["user_fees_annual_usd"],
            "user_yield_yr": rg["user_yield_annual_usd"],
            "user_rebates_yr": 0.0,
            "user_net_yr": rg["user_net_annual_usd"],
            "treasury_net_yr": rg["treasury_annual_usd"],
            "treasury_take_pct": rg["treasury_take_rate"] * 100.0,
            "vs_railgun_treasury_x": 1.0,
        },
        {
            "protocol": p2["name"],
            "user_fees_yr": 0.0,
            "user_yield_yr": p2["user_yield_annual_usd"],
            "user_rebates_yr": 0.0,
            "user_net_yr": p2["user_net_annual_usd"],
            "treasury_net_yr": p2["treasury_annual_usd"],
            "treasury_take_pct": p2["treasury_take_rate"] * 100.0,
            "vs_railgun_treasury_x": (p2["treasury_annual_usd"] / rg["treasury_annual_usd"]) if rg["treasury_annual_usd"] > 0 else 0.0,
        },
    ]

    # Cumulative 36-month treasury comparison series (Q3)
    rg_monthly = rg["treasury_annual_usd"] / 12.0
    p2_monthly = p2["treasury_annual_usd"] / 12.0
    cum_armada = 0.0
    cum_rg = 0.0
    cum_p2 = 0.0
    cum_series = []
    for r in sim:
        cum_armada += r["net_treasury_delta_usd"]
        cum_rg += rg_monthly
        cum_p2 += p2_monthly
        cum_series.append(
            {
                "month": int(r["month"]),
                "armada_cum_net_usd": cum_armada,
                "armada_treasury_pool_usd": r["treasury_end_usd"],
                "railgun_cum_usd": cum_rg,
                "pp_v2_cum_usd": cum_p2,
                "rebate_coverage_pct": r["rebate_coverage_pct"] * 100.0,
                "armada_monthly_net_usd": r["net_treasury_delta_usd"],
                "railgun_monthly_usd": rg_monthly,
                "pp_v2_monthly_usd": p2_monthly,
            }
        )

    dwell = comparative_dwell_curves(lv, peers, sim[-1]["rebate_coverage_pct"])
    channels = compare_channel_fee_designs(data, lv, peers)
    stress = scale_and_apy_stress(data, lv)

    return {
        "levers": asdict(lv),
        "blended_treasury_apy": lv.blended_treasury_apy,
        "peers": peers,
        "scorecard": scorecard,
        "channels": channels,
        "dwell": dwell,
        "cum_series": cum_series,
        "stress": stress,
        "m36_treasury_pool_usd": sim[-1]["treasury_end_usd"],
        "m36_rebate_coverage_pct": sim[-1]["rebate_coverage_pct"] * 100.0,
        "yr1_treasury_net_usd": armada_yr1_treasury_net,
        "yr3_treasury_net_usd": armada_yr3_treasury_net,
        "yr3_user_net_usd": armada_yr3_user_net,
    }


def run_self_tests() -> None:
    """Verify segregation, accounting conservation, comparative ratios, and boundary validation."""
    data = model.load_data()
    lv = V2Levers()
    res = evaluate_comparative(data, lv)
    sim = simulate_treasury(lv)
    assert len(sim) == lv.horizon_months

    # 1. Exact Treasury balance accounting across entire horizon (zero commingling)
    bal = lv.initial_treasury_usd
    for row in sim:
        assert abs(row["treasury_start_usd"] - bal) < 1e-6
        expected_end = (
            bal
            + row["total_fee_inflows_usd"]
            + row["treasury_strategy_yield_usd"]
            - row["hub_total_cost_usd"]
            - row["rebates_paid_usd"]
        )
        assert abs(row["treasury_end_usd"] - expected_end) < 1e-6
        assert row["protocol_yield_take_usd"] == 0.0
        assert row["rebates_paid_usd"] <= row["eligible_user_fees_usd"] * lv.rebate_cap_pct + 1e-6
        bal = row["treasury_end_usd"]

    # 2. Comparative scorecard invariants
    assert len(res["scorecard"]) == 4
    rg_row = res["scorecard"][2]
    assert abs(rg_row["vs_railgun_treasury_x"] - 1.0) < 1e-9
    assert rg_row["user_net_yr"] < 0  # Railgun users pay 50 bps and earn 0 native yield

    # 3. Fixed-pct rebate mode stays solvent
    res_fix = evaluate_comparative(data, V2Levers(rebate_mode="fixed_pct", fixed_rebate_pct=0.50))
    assert res_fix["m36_treasury_pool_usd"] >= 0.0

    # 4. Illegal states rejected at V2Levers boundary
    for bad in (
        {"strat_lido_weight": 0.5, "strat_aave_weight": 0.5, "strat_hub_weight": 0.5},
        {"default_yield_adoption": 1.2},
        {"rebate_cap_pct": -0.1},
        {"tvl_usd": -100.0},
    ):
        try:
            V2Levers(**bad)
            raise AssertionError(f"Expected ValueError for {bad}")
        except ValueError:
            pass


if __name__ == "__main__":
    run_self_tests()
    data = model.load_data()
    res = evaluate_comparative(data)
    sc = res["scorecard"]
    print(
        f"OK: model_v2.py comparative tests passed @ ${res['levers']['tvl_usd']/1e6:.0f}M TVL | "
        f"Armada Yr3 Net Treasury=${sc[1]['treasury_net_yr']:,.0f}/yr ({sc[1]['vs_railgun_treasury_x']:.2f}x Railgun) | "
        f"Armada Yr3 User Net=${sc[1]['user_net_yr']:,.0f}/yr vs Railgun=${sc[2]['user_net_yr']:,.0f}/yr vs PP v2=${sc[3]['user_net_yr']:,.0f}/yr"
    )
