"""Armada v2 Fee Model — Segregated User Funds + Coupled Hub & Multi-Strategy Treasury.

Pure standard-library Python (zero third-party dependencies) so the exact same
authoritative model runs in CI tests, JupyterLab/Voilà, and Voici/JupyterLite Pyodide.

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

RebateMode = Literal["yield_funded", "fixed_pct"]

GAMEABLE_IDEA_KEYS: frozenset[str] = frozenset(
    {"free_allowance_10k", "progressive_deposit_fee"}
)


@dataclass(frozen=True)
class V2Levers:
    """Typed, validated levers for Armada v2."""

    # Scale & activity (anchored to baseline Railgun turnover by default)
    tvl_usd: float = 1_000_000_000.0
    annual_tvl_growth_pct: float = 0.0  # 0% = steady-state TVL; >0% = growth ramp
    annual_inflow_turnover: float = 6.650756423  # Railgun 12m baseline
    avg_deposit_usd: float = 15_000.0

    # Upfront deposit fee (non-gameable, split-neutral)
    deposit_fee_bps: float = 50.0

    # User conservative Ethereum yield (Pool + Armada Nitro continuity)
    # App defaults to a very safe strategy (e.g. Lido ~3.0%); users may opt out to 0%.
    user_safe_apy: float = 0.030  # 3.0% Lido-like conservative ETH yield
    default_yield_adoption: float = 0.85  # 85% keep safe default; 15% choose no yield
    protocol_yield_take: float = 0.0  # Optional protocol slice of user yield (0% = users keep 100%)

    # Armada Nitro channel open / close fee design (all fees flow into Treasury)
    channel_open_fee_bps: float = 0.0
    channel_close_fee_bps: float = 0.0
    channel_open_fee_usd: float = 5.0  # Flat gas-recovery fee per channel open
    channel_close_fee_usd: float = 5.0  # Flat gas-recovery fee per channel close
    channel_cycles_per_deposit: float = 0.50  # Avg open+close cycles per shielded deposit
    nitro_collateral_share: float = 0.60  # Share of deposit volume cycled through Nitro channels
    hub_clearing_spread_bps: float = 0.0  # Optional off-chain clearing spread (bps)
    hub_clearing_volume_x_tvl: float = 2.0  # Annual off-chain Nitro clearing volume (x TVL)
    hub_gas_cost_per_cycle_usd: float = 8.0  # L1 adjudicator gas cost per open+close cycle
    hub_fixed_ops_monthly_usd: float = 25_000.0

    # Coupled Armada Treasury multi-strategy asset pool
    initial_treasury_usd: float = 5_000_000.0
    strat_lido_weight: float = 0.40
    strat_lido_apy: float = 0.030  # Ultra-safe staked ETH (Lido)
    strat_aave_weight: float = 0.40
    strat_aave_apy: float = 0.04044302593  # Conservative lending (Aave v3 USDC Nov 2026)
    strat_hub_weight: float = 0.20
    strat_hub_apy: float = 0.070  # Hub Nitro liquidity / base ETH yield + clearing spread

    # User fee rebate policy (paid out by Treasury to depositing users)
    rebate_mode: RebateMode = "yield_funded"
    rebate_cap_pct: float = 1.0  # Max fraction of a user's fees that can be rebated (1.0 = 100%)
    treasury_yield_to_rebates_pct: float = 0.80  # Share of Treasury strategy yield allocated to rebates
    fixed_rebate_pct: float = 0.50  # Used when rebate_mode == "fixed_pct"
    rebate_eligible_only_default_yield: bool = True  # Only users in safe default yield earn rebates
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
    """Compute monthly gross fee inflows and Hub operating costs at a given TVL."""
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

    # Segregated user yield (strictly on user principal)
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
    """Simulate month-by-month coupled Hub -> Treasury asset pool & rebate payouts."""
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
            # Paid strictly out of Treasury strategy yield -> Treasury principal never shrinks from rebates
            available_yield_budget = treasury_strategy_yield * levers.treasury_yield_to_rebates_pct
            rebates_paid = min(max_rebate_cap, available_yield_budget)
        else:
            # Target fixed % rebate, bounded by Treasury solvency (never commingles user funds)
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

        # Exact accounting conservation check (zero commingling)
        assert abs((treasury_end - treasury_start) - net_treasury_delta) < 1e-6
        assert rebates_paid <= max_rebate_cap + 1e-6

        rebate_coverage_pct = (
            rebates_paid / fl["eligible_user_fees_usd"]
            if fl["eligible_user_fees_usd"] > 0
            else 0.0
        )
        yield_sustainability_ratio = (
            treasury_strategy_yield / max_rebate_cap if max_rebate_cap > 0 else 0.0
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
                "yield_sustainability_ratio": yield_sustainability_ratio,
                "effective_user_fee_bps": (
                    ((fl["deposit_fees_usd"] + fl["channel_fees_usd"] - rebates_paid) / fl["monthly_inflow_usd"]) * 10_000.0
                    if fl["monthly_inflow_usd"] > 0
                    else 0.0
                ),
            }
        )
        treasury_bal = treasury_end

    return rows


def user_dwell_curve(
    levers: V2Levers,
    rebate_fraction_of_fees: float,
    deposit_usd: float | None = None,
    days_grid: tuple[int, ...] = (1, 7, 14, 30, 45, 60, 90, 120, 180, 270, 365),
) -> dict[str, Any]:
    """Compute segregated user net economics across dwell time (Pool + Nitro)."""
    amt = deposit_usd if deposit_usd is not None else levers.avg_deposit_usd
    dep_fee = amt * (levers.deposit_fee_bps / 10_000.0)
    ch_fee = (
        amt
        * levers.nitro_collateral_share
        * ((levers.channel_open_fee_bps + levers.channel_close_fee_bps) / 10_000.0)
        + levers.channel_cycles_per_deposit
        * (levers.channel_open_fee_usd + levers.channel_close_fee_usd)
    )
    gross_fees = dep_fee + ch_fee
    net_principal = amt - dep_fee  # Strictly segregated user principal
    rebate_usd = gross_fees * min(1.0, max(0.0, rebate_fraction_of_fees))
    net_fee_after_rebate = gross_fees - rebate_usd

    user_net_apy = levers.user_safe_apy * (1.0 - levers.protocol_yield_take)

    def _breakeven_days(fee_to_cover: float) -> float | None:
        if user_net_apy <= 0 or net_principal <= 0:
            return None
        return fee_to_cover / (net_principal * user_net_apy / 365.0)

    points = []
    for d in days_grid:
        y_safe = net_principal * user_net_apy * (d / 365.0)
        points.append(
            {
                "days": d,
                "no_yield_net_pnl_usd": -gross_fees,
                "safe_yield_no_rebate_pnl_usd": y_safe - gross_fees,
                "safe_yield_with_rebate_pnl_usd": y_safe - net_fee_after_rebate,
                "no_yield_net_bps": (-gross_fees / amt) * 10_000.0,
                "safe_yield_no_rebate_bps": ((y_safe - gross_fees) / amt) * 10_000.0,
                "safe_yield_with_rebate_bps": ((y_safe - net_fee_after_rebate) / amt) * 10_000.0,
            }
        )

    return {
        "deposit_usd": amt,
        "gross_fees_usd": gross_fees,
        "gross_fees_bps": (gross_fees / amt) * 10_000.0,
        "rebate_usd": rebate_usd,
        "net_fee_after_rebate_bps": (net_fee_after_rebate / amt) * 10_000.0,
        "breakeven_days_no_rebate": _breakeven_days(gross_fees),
        "breakeven_days_with_rebate": _breakeven_days(net_fee_after_rebate),
        "points": points,
    }


def compare_channel_fee_designs(levers: V2Levers) -> list[dict[str, Any]]:
    """Compare concrete Nitro channel open/close fee designs at current levers."""
    presets = [
        ("A. Free channels ($0 / 0 bps)", 0.0, 0.0, 0.0, 0.0),
        ("B. Flat gas recovery ($5 open + $5 close)", 0.0, 0.0, 5.0, 5.0),
        ("C. Small symmetric bps (5 + 5 bps)", 5.0, 5.0, 0.0, 0.0),
        ("D. Close-only fee (0 open + 10 bps close)", 0.0, 10.0, 0.0, 0.0),
        ("E. Active levers (current)", levers.channel_open_fee_bps, levers.channel_close_fee_bps, levers.channel_open_fee_usd, levers.channel_close_fee_usd),
    ]
    base_dict = asdict(levers)
    out = []
    for name, ob, cb, ou, cu in presets:
        d = {
            **base_dict,
            "channel_open_fee_bps": ob,
            "channel_close_fee_bps": cb,
            "channel_open_fee_usd": ou,
            "channel_close_fee_usd": cu,
        }
        lv = V2Levers(**d)
        sim = simulate_treasury(lv)
        yr1 = sim[:12]
        m12 = sim[min(11, len(sim) - 1)]
        ch_rev_yr1 = sum(r["channel_fees_usd"] for r in yr1)
        gas_yr1 = sum(r["hub_gas_cost_usd"] for r in yr1)
        tot_inflow_yr1 = sum(r["total_fee_inflows_usd"] for r in yr1)
        dwell = user_dwell_curve(lv, m12["rebate_coverage_pct"])
        out.append(
            {
                "design": name,
                "channel_fees_yr1_usd": ch_rev_yr1,
                "hub_gas_yr1_usd": gas_yr1,
                "gas_coverage_x": (ch_rev_yr1 / gas_yr1) if gas_yr1 > 0 else 0.0,
                "total_fee_inflows_yr1_usd": tot_inflow_yr1,
                "user_total_fee_bps": dwell["gross_fees_bps"],
                "breakeven_days_no_rebate": dwell["breakeven_days_no_rebate"],
                "breakeven_days_with_rebate": dwell["breakeven_days_with_rebate"],
                "treasury_end_usd": sim[-1]["treasury_end_usd"],
            }
        )
    return out


def evaluate_v2(levers: V2Levers | None = None) -> dict[str, Any]:
    """Full Armada v2 evaluation."""
    lv = levers if levers is not None else V2Levers()
    sim = simulate_treasury(lv)
    yr1 = sim[: min(12, len(sim))]
    last = sim[-1]

    # Required Treasury pool to fund 100% of steady-state eligible rebates purely from Treasury yield
    annual_eligible_fees_m1 = sim[0]["eligible_user_fees_usd"] * 12.0 * lv.rebate_cap_pct
    blended_apy = lv.blended_treasury_apy
    eff_rebate_apy = blended_apy * lv.treasury_yield_to_rebates_pct
    self_sustaining_treasury_usd = (
        annual_eligible_fees_m1 / eff_rebate_apy if eff_rebate_apy > 0 else None
    )

    first_full_rebate_month = next(
        (int(r["month"]) for r in sim if r["rebate_coverage_pct"] >= lv.rebate_cap_pct - 1e-4),
        None,
    )

    dwell_m1 = user_dwell_curve(lv, sim[0]["rebate_coverage_pct"])
    dwell_end = user_dwell_curve(lv, last["rebate_coverage_pct"])

    return {
        "levers": asdict(lv),
        "blended_treasury_apy": blended_apy,
        "self_sustaining_treasury_usd": self_sustaining_treasury_usd,
        "first_full_rebate_month": first_full_rebate_month,
        "yr1_summary": {
            "deposit_fees_usd": sum(r["deposit_fees_usd"] for r in yr1),
            "channel_fees_usd": sum(r["channel_fees_usd"] for r in yr1),
            "hub_clearing_fees_usd": sum(r["hub_clearing_fees_usd"] for r in yr1),
            "protocol_yield_take_usd": sum(r["protocol_yield_take_usd"] for r in yr1),
            "total_fee_inflows_usd": sum(r["total_fee_inflows_usd"] for r in yr1),
            "treasury_strategy_yield_usd": sum(r["treasury_strategy_yield_usd"] for r in yr1),
            "hub_total_cost_usd": sum(r["hub_total_cost_usd"] for r in yr1),
            "rebates_paid_usd": sum(r["rebates_paid_usd"] for r in yr1),
            "net_treasury_addition_usd": sum(r["net_treasury_delta_usd"] for r in yr1),
            "segregated_user_net_yield_usd": sum(r["net_user_yield_usd"] for r in yr1),
            "treasury_end_yr1_usd": yr1[-1]["treasury_end_usd"],
            "treasury_end_horizon_usd": last["treasury_end_usd"],
            "rebate_coverage_end_pct": last["rebate_coverage_pct"],
        },
        "monthly_sim": sim,
        "dwell_start": dwell_m1,
        "dwell_end": dwell_end,
        "channel_comparison": compare_channel_fee_designs(lv),
    }


def run_self_tests() -> None:
    """Verify segregation, accounting conservation, and boundary validation."""
    lv = V2Levers()
    res = evaluate_v2(lv)
    sim = res["monthly_sim"]
    assert len(sim) == lv.horizon_months

    # 1. Exact Treasury balance accounting across entire horizon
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
        # User yield never leaks into Treasury inflows when protocol_yield_take == 0
        assert row["protocol_yield_take_usd"] == 0.0
        assert row["rebates_paid_usd"] <= row["eligible_user_fees_usd"] * lv.rebate_cap_pct + 1e-6
        bal = row["treasury_end_usd"]

    # 2. Fixed-pct rebate mode respects solvency and cap
    res_fix = evaluate_v2(V2Levers(rebate_mode="fixed_pct", fixed_rebate_pct=0.50))
    assert all(r["treasury_end_usd"] >= -1e-6 for r in res_fix["monthly_sim"])

    # 3. Illegal states rejected at V2Levers boundary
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
    res = evaluate_v2()
    s = res["yr1_summary"]
    print(
        f"OK: model_v2.py self-tests passed. "
        f"Blended Treasury APY={res['blended_treasury_apy']*100:.2f}% | "
        f"Yr1 Fee Inflows=${s['total_fee_inflows_usd']:,.0f} | "
        f"Yr1 Treasury Yield=${s['treasury_strategy_yield_usd']:,.0f} | "
        f"Yr1 Rebates=${s['rebates_paid_usd']:,.0f} | "
        f"Yr3 Treasury=${s['treasury_end_horizon_usd']:,.0f} "
        f"(M36 rebate coverage={s['rebate_coverage_end_pct']*100:.1f}%)"
    )
