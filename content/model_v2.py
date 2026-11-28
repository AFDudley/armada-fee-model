"""Armada v2 Fee Model — Comparative Earnings for Shielded Users & Treasuries.

Pure standard-library Python (zero third-party dependencies) so the exact same
authoritative model runs in CI tests, JupyterLab/Voilà, and Voici/JupyterLite Pyodide.

Compares four models apples-to-apples on the SAME asset and SAME TVL:
  1. Armada v2 (50 bps upfront deposit, segregated safe default yield across Pool + Nitro,
     0% user yield take, coupled Hub -> multi-strategy Treasury, optional Treasury rebates)
  2. Railgun (RAIL DAO / tokenholders — 25 bps in + 25 bps out, 0% native yield)
  3. Privacy Pools v2 (0xbow — 0 bps entry, 20% of Aave yield, no public token share today)
  4. Armada v1 (S1 Current — 50 bps shield + 15% take on 30% opt-in yield)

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
5. Non-gameable, user-aligned fee schedules only: Excludes gameable splitting
   traps (#12, #15) and unsegregated idle-float capture (#2).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

import model

RebateMode = Literal["yield_funded", "fixed_pct"]
AssetMode = Literal["eth", "usdc", "blended"]

EXCLUDED_V1_IDEAS: dict[str, str] = {
    "keep_idle_float": "Excluded (takes 100% of non-opted-in user yield)",
    "free_allowance_10k": "Excluded (gameable via deposit splitting)",
    "progressive_deposit_fee": "Excluded (gameable via deposit splitting)",
}

# Backwards-compatible alias
GAMEABLE_IDEA_KEYS: frozenset[str] = frozenset(EXCLUDED_V1_IDEAS.keys())

CHANNEL_PRESETS: dict[str, tuple[str, float, float, float, float]] = {
    "free": ("A. Free channels ($0 / 0 bps)", 0.0, 0.0, 0.0, 0.0),
    "flat_gas": ("B. Flat gas recovery ($5 open + $5 close)", 0.0, 0.0, 5.0, 5.0),
    "small_bps": ("C. Small symmetric bps (5 + 5 bps)", 5.0, 5.0, 0.0, 0.0),
    "close_only": ("D. Close-only fee (0 open + 10 bps close)", 0.0, 10.0, 0.0, 0.0),
}

LIDO_CONSERVATIVE_ETH_APY = 0.030  # ~3.0% conservative Ethereum staking yield (Lido)


@dataclass(frozen=True)
class V2Levers:
    """Typed, validated levers for Armada v2."""

    asset_mode: AssetMode = "eth"  # "eth" | "usdc" | "blended" (PP v2 60% stables / 40% ETH)
    tvl_usd: float = 100_000_000.0
    annual_tvl_growth_pct: float = 0.0
    annual_inflow_turnover: float = 6.650756423  # Railgun 12m baseline
    avg_deposit_usd: float = 15_000.0

    # Upfront deposit fee (non-gameable, split-neutral)
    deposit_fee_bps: float = 50.0

    # User conservative Ethereum yield (Pool + Armada Nitro continuity)
    # None -> derived apples-to-apples from asset_mode & latest data.json Aave rates
    user_safe_apy: float | None = None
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
    rebates_enabled: bool = True
    rebate_mode: RebateMode = "yield_funded"
    rebate_cap_pct: float = 1.0
    treasury_yield_to_rebates_pct: float = 0.80
    fixed_rebate_pct: float = 0.50
    rebate_eligible_only_default_yield: bool = True
    horizon_months: int = 36

    def __post_init__(self) -> None:
        if self.asset_mode not in ("eth", "usdc", "blended"):
            raise ValueError(f"Unsupported asset_mode: {self.asset_mode}")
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


def asset_yield_rates(data: dict[str, Any], asset_mode: AssetMode) -> dict[str, Any]:
    """Return apples-to-apples gross Ethereum yield rates for Armada v2, PP v2, and Armada v1."""
    latest_aave = data["aave_rates"][-1]
    aave_usdc = latest_aave["usdc_apy"]  # ~4.04%
    aave_usdt = latest_aave["usdt_apy"]  # ~3.62%
    aave_weth = latest_aave["weth_apy"]  # ~1.43%

    # PP v2 on-chain wrapper weights (ppUSDC 41.7%, ppUSDT 18.1%, ppETH 40.2%)
    wrappers = model.compute_enriched_series(data, 25.0)["pp_v2_wrappers"]
    tot_w = sum(w["tvl_usd"] for w in wrappers) or 1.0
    w_usdc = wrappers[0]["tvl_usd"] / tot_w
    w_usdt = wrappers[1]["tvl_usd"] / tot_w
    w_eth = wrappers[2]["tvl_usd"] / tot_w

    if asset_mode == "eth":
        return {
            "label": "ETH (Armada: Lido ~3.0% vs. PP v2: Aave WETH ~1.43%)",
            "short_label": "ETH",
            "armada_safe_apy": LIDO_CONSERVATIVE_ETH_APY,
            "pp_v2_gross_apy": aave_weth,
            "v1_optin_apy": aave_weth,
        }
    if asset_mode == "usdc":
        return {
            "label": "USDC (Armada & PP v2: Aave v3 USDC ~4.04%)",
            "short_label": "USDC",
            "armada_safe_apy": aave_usdc,
            "pp_v2_gross_apy": aave_usdc,
            "v1_optin_apy": aave_usdc,
        }
    # Blended: PP v2's actual on-chain 60% stables / 40% ETH mix
    armada_blend = w_usdc * aave_usdc + w_usdt * aave_usdt + w_eth * LIDO_CONSERVATIVE_ETH_APY
    pp2_blend = w_usdc * aave_usdc + w_usdt * aave_usdt + w_eth * aave_weth
    return {
        "label": f"PP v2 Mix ({(w_usdc+w_usdt)*100:.0f}% stables / {w_eth*100:.0f}% ETH)",
        "short_label": "Blended",
        "armada_safe_apy": armada_blend,
        "pp_v2_gross_apy": pp2_blend,
        "v1_optin_apy": pp2_blend,
    }


def _resolved_user_apy(data: dict[str, Any], levers: V2Levers) -> float:
    if levers.user_safe_apy is not None:
        return levers.user_safe_apy
    return asset_yield_rates(data, levers.asset_mode)["armada_safe_apy"]


def _monthly_flows(tvl_usd: float, levers: V2Levers, user_apy: float) -> dict[str, float]:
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
    gross_user_yield = tvl_usd * levers.default_yield_adoption * (user_apy / 12.0)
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


def simulate_treasury(data: dict[str, Any], levers: V2Levers) -> list[dict[str, float]]:
    """Simulate month-by-month coupled Hub -> Treasury asset pool & user rebates."""
    user_apy = _resolved_user_apy(data, levers)
    blended_apy = levers.blended_treasury_apy
    monthly_growth = (1.0 + levers.annual_tvl_growth_pct / 100.0) ** (1.0 / 12.0) - 1.0

    treasury_bal = levers.initial_treasury_usd
    rows: list[dict[str, float]] = []

    for month in range(1, levers.horizon_months + 1):
        tvl_m = levers.tvl_usd * ((1.0 + monthly_growth) ** (month - 1))
        fl = _monthly_flows(tvl_m, levers, user_apy)

        treasury_start = treasury_bal
        treasury_strategy_yield = treasury_start * (blended_apy / 12.0)
        max_rebate_cap = fl["eligible_user_fees_usd"] * levers.rebate_cap_pct

        if not levers.rebates_enabled:
            rebates_paid = 0.0
        elif levers.rebate_mode == "yield_funded":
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
            }
        )
        treasury_bal = treasury_end

    return rows


def peer_benchmarks(
    data: dict[str, Any],
    tvl_usd: float,
    asset_mode: AssetMode,
    pp2_gross_apy_override: float | None = None,
) -> dict[str, Any]:
    """Derive apples-to-apples Railgun, PP v2, and Armada v1 benchmarks directly from model.py."""
    rates = asset_yield_rates(data, asset_mode)
    pp2_gross_apy = pp2_gross_apy_override if pp2_gross_apy_override is not None else rates["pp_v2_gross_apy"]
    v1_apy = pp2_gross_apy_override if pp2_gross_apy_override is not None else rates["v1_optin_apy"]

    v1_levers = model.ModelLevers.from_data(
        data, {"model_tvl_usd": tvl_usd, "aave_usdc_apy": v1_apy}
    )
    base = model.evaluate(data, v1_levers)
    rg = base["baselines"]["railgun"]
    p2 = base["baselines"]["pp_v2"]
    wrappers = base["series"]["pp_v2_wrappers"]
    pp2_fee_share = (wrappers[0]["fee_bps"] / 10_000.0) if wrappers else 0.20

    # 1. Railgun: 100% of protocol fees to RAIL DAO / stakers; 0% native yield
    rg_take_rate = rg["take_rate_on_tvl"]
    rg_treasury_annual = tvl_usd * rg_take_rate
    rg_user_fees_annual = rg_treasury_annual
    rg_user_net_annual = -rg_user_fees_annual

    # 2. Privacy Pools v2: 0 bps entry, 20% of Aave yield to 0xbow (no public token share today)
    pp2_gross_yield_annual = tvl_usd * pp2_gross_apy
    pp2_treasury_annual = pp2_gross_yield_annual * pp2_fee_share
    pp2_user_yield_annual = pp2_gross_yield_annual * (1.0 - pp2_fee_share)

    # 3. Armada v1 (S1 Current): 50 bps shield + 15% take on 30% opt-in yield (no Nitro yield continuity)
    s1 = base["armada"]["scenarios"][0]
    v1_opt_in = v1_levers.yield_opt_in_share  # 30%
    v1_yield_take = v1_levers.s1_s2_yield_fee  # 15%
    v1_gross_user_yield = tvl_usd * v1_opt_in * v1_apy
    v1_user_yield_net = v1_gross_user_yield * (1.0 - v1_yield_take)
    v1_user_fees = s1["edge_usd"]
    v1_user_net = v1_user_yield_net - v1_user_fees
    v1_treasury = s1["total_usd"]

    return {
        "tvl_usd": tvl_usd,
        "asset_mode": asset_mode,
        "rates": rates,
        "railgun": {
            "name": "Railgun (RAIL DAO / stakers)",
            "treasury_take_rate": rg_take_rate,
            "treasury_annual_usd": rg_treasury_annual,
            "user_fees_annual_usd": rg_user_fees_annual,
            "user_yield_annual_usd": 0.0,
            "user_rebates_annual_usd": 0.0,
            "user_net_annual_usd": rg_user_net_annual,
            "user_edge_fee_bps": 2.0 * base["levers"]["railgun_protocol_fee_bps"],
            "avg_days_in_pool": rg["avg_days_in_pool"],
        },
        "pp_v2": {
            "name": "Privacy Pools v2 (0xbow — no token share)",
            "gross_apy": pp2_gross_apy,
            "pp2_yield_take": pp2_fee_share,
            "treasury_take_rate": pp2_gross_apy * pp2_fee_share,
            "realized_launch_take_rate": p2["take_rate_on_tvl"],
            "treasury_annual_usd": pp2_treasury_annual,
            "user_fees_annual_usd": 0.0,
            "user_yield_annual_usd": pp2_user_yield_annual,
            "user_rebates_annual_usd": 0.0,
            "user_net_annual_usd": pp2_user_yield_annual,
            "user_edge_fee_bps": 0.0,
        },
        "armada_v1": {
            "name": "Armada v1 (S1: 50 bps + 30% opt-in yield)",
            "opt_in_share": v1_opt_in,
            "yield_take": v1_yield_take,
            "gross_apy": v1_apy,
            "treasury_take_rate": (v1_treasury / tvl_usd) if tvl_usd > 0 else 0.0,
            "treasury_annual_usd": v1_treasury,
            "user_fees_annual_usd": v1_user_fees,
            "user_yield_annual_usd": v1_user_yield_net,
            "user_rebates_annual_usd": 0.0,
            "user_net_annual_usd": v1_user_net,
            "user_edge_fee_bps": v1_levers.s1_shield_fee_bps,
        },
    }


def comparative_dwell_curves(
    data: dict[str, Any],
    levers: V2Levers,
    peers: dict[str, Any],
    rebate_fraction_of_fees: float,
    days_grid: tuple[int, ...] = (1, 7, 14, 30, 45, 60, 90, 120, 180, 270, 365),
) -> dict[str, Any]:
    """Compare shielded user net return (bps) across dwell time on the SAME asset."""
    user_apy = _resolved_user_apy(data, levers)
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

    armada_user_apy = user_apy * (1.0 - levers.protocol_yield_take)
    pp2_user_apy = peers["pp_v2"]["gross_apy"] * (1.0 - peers["pp_v2"]["pp2_yield_take"])
    v1_expected_apy = (
        peers["armada_v1"]["opt_in_share"]
        * peers["armada_v1"]["gross_apy"]
        * (1.0 - peers["armada_v1"]["yield_take"])
    )
    rg_fee_bps = peers["railgun"]["user_edge_fee_bps"]

    def _be_days(fee_usd: float) -> float | None:
        if armada_user_apy <= 0 or net_principal <= 0:
            return None
        return fee_usd / (net_principal * armada_user_apy / 365.0)

    # Days until Armada v2 overtakes PP v2 on the same asset
    overtake_pp2_days: float | None = None
    if armada_user_apy > pp2_user_apy:
        # net_principal/amt * armada_user_apy * d/365 - net_fee_after_rebate/amt = pp2_user_apy * d/365
        slope_diff = ((net_principal / amt) * armada_user_apy - pp2_user_apy) / 365.0
        if slope_diff > 0:
            overtake_pp2_days = (net_fee_after_rebate / amt) / slope_diff

    points = []
    for d in days_grid:
        armada_y = net_principal * armada_user_apy * (d / 365.0)
        pp2_y_bps = pp2_user_apy * (d / 365.0) * 10_000.0
        v1_bps = v1_expected_apy * (d / 365.0) * 10_000.0 - peers["armada_v1"]["user_edge_fee_bps"]
        points.append(
            {
                "days": d,
                "railgun_bps": -rg_fee_bps,
                "pp_v2_bps": pp2_y_bps,
                "armada_v1_bps": v1_bps,
                "armada_safe_no_rebate_bps": ((armada_y - gross_fees) / amt) * 10_000.0,
                "armada_safe_with_rebate_bps": ((armada_y - net_fee_after_rebate) / amt) * 10_000.0,
            }
        )

    return {
        "armada_user_apy": armada_user_apy,
        "pp2_user_apy": pp2_user_apy,
        "gross_fees_bps": (gross_fees / amt) * 10_000.0,
        "net_fee_after_rebate_bps": (net_fee_after_rebate / amt) * 10_000.0,
        "breakeven_days_no_rebate": _be_days(gross_fees),
        "breakeven_days_with_rebate": _be_days(net_fee_after_rebate),
        "overtake_pp2_days": overtake_pp2_days,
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
        sim = simulate_treasury(data, lv)
        yr1 = sim[:12]
        yr3 = sim[-12:]
        ch_yr1 = sum(r["channel_fees_usd"] for r in yr1)
        gas_yr1 = sum(r["hub_gas_cost_usd"] for r in yr1)
        net_tr_yr1 = sum(r["net_treasury_delta_usd"] for r in yr1)
        net_tr_yr3 = sum(r["net_treasury_delta_usd"] for r in yr3)
        dwell = comparative_dwell_curves(data, lv, peers, sim[-1]["rebate_coverage_pct"])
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
            init_tr = min(levers.initial_treasury_usd, tvl * 0.05)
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
            # In ETH mode, PP v2 Aave WETH earns ~half of Lido staking yield; in USDC mode, same APY
            pp2_regime_apy = apy * 0.48 if levers.asset_mode == "eth" else apy
            peers = peer_benchmarks(data, tvl, levers.asset_mode, pp2_gross_apy_override=pp2_regime_apy)
            sim = simulate_treasury(data, lv)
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
    """Full 4-model comparative evaluation: Armada v2 vs. Railgun vs. PP v2 vs. Armada v1."""
    lv = levers if levers is not None else V2Levers()
    peers = peer_benchmarks(data, lv.tvl_usd, lv.asset_mode)
    sim = simulate_treasury(data, lv)
    yr1 = sim[: min(12, len(sim))]
    yr3 = sim[-min(12, len(sim)) :]

    a1_fees = sum(r["deposit_fees_usd"] + r["channel_fees_usd"] for r in yr1)
    a1_yield = sum(r["net_user_yield_usd"] for r in yr1)
    a1_reb = sum(r["rebates_paid_usd"] for r in yr1)
    a1_user_net = a1_yield + a1_reb - a1_fees
    a1_tr_net = sum(r["net_treasury_delta_usd"] for r in yr1)

    a3_fees = sum(r["deposit_fees_usd"] + r["channel_fees_usd"] for r in yr3)
    a3_yield = sum(r["net_user_yield_usd"] for r in yr3)
    a3_reb = sum(r["rebates_paid_usd"] for r in yr3)
    a3_user_net = a3_yield + a3_reb - a3_fees
    a3_tr_net = sum(r["net_treasury_delta_usd"] for r in yr3)

    rg = peers["railgun"]
    p2 = peers["pp_v2"]
    v1 = peers["armada_v1"]

    def _row(
        key: str,
        name: str,
        u_fees: float,
        u_yield: float,
        u_reb: float,
        u_net: float,
        tr_net: float,
    ) -> dict[str, Any]:
        return {
            "key": key,
            "protocol": name,
            "user_fees_yr": u_fees,
            "user_yield_yr": u_yield,
            "user_rebates_yr": u_reb,
            "user_net_yr": u_net,
            "treasury_net_yr": tr_net,
            "total_value_created_yr": u_net + tr_net,
            "treasury_take_pct": (tr_net / lv.tvl_usd) * 100.0 if lv.tvl_usd > 0 else 0.0,
            "vs_railgun_treasury_x": (tr_net / rg["treasury_annual_usd"]) if rg["treasury_annual_usd"] > 0 else 0.0,
        }

    scorecard = [
        _row("armada_v2_yr3", "Armada v2 (Year 3, compounded)", a3_fees, a3_yield, a3_reb, a3_user_net, a3_tr_net),
        _row("armada_v2_yr1", "Armada v2 (Year 1)", a1_fees, a1_yield, a1_reb, a1_user_net, a1_tr_net),
        _row("railgun", rg["name"], rg["user_fees_annual_usd"], 0.0, 0.0, rg["user_net_annual_usd"], rg["treasury_annual_usd"]),
        _row("pp_v2", p2["name"], 0.0, p2["user_yield_annual_usd"], 0.0, p2["user_net_annual_usd"], p2["treasury_annual_usd"]),
        _row("armada_v1", v1["name"], v1["user_fees_annual_usd"], v1["user_yield_annual_usd"], 0.0, v1["user_net_annual_usd"], v1["treasury_annual_usd"]),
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
            }
        )

    dwell = comparative_dwell_curves(data, lv, peers, sim[-1]["rebate_coverage_pct"])
    channels = compare_channel_fee_designs(data, lv, peers)
    stress = scale_and_apy_stress(data, lv)

    return {
        "levers": asdict(lv),
        "resolved_user_apy": _resolved_user_apy(data, lv),
        "blended_treasury_apy": lv.blended_treasury_apy,
        "peers": peers,
        "scorecard": scorecard,
        "channels": channels,
        "dwell": dwell,
        "cum_series": cum_series,
        "stress": stress,
        "m36_treasury_pool_usd": sim[-1]["treasury_end_usd"],
        "m36_rebate_coverage_pct": sim[-1]["rebate_coverage_pct"] * 100.0,
    }


def run_self_tests() -> None:
    """Verify segregation, accounting conservation, apples-to-apples comparisons, and invariants."""
    data = model.load_data()
    for mode in ("eth", "usdc", "blended"):
        lv = V2Levers(asset_mode=mode)
        res = evaluate_comparative(data, lv)
        sim = simulate_treasury(data, lv)
        assert len(sim) == lv.horizon_months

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

        # On every asset mode, Armada v2 gives users strictly higher net return than both Railgun and Armada v1
        by_key = {r["key"]: r for r in res["scorecard"]}
        assert by_key["armada_v2_yr3"]["user_net_yr"] > by_key["railgun"]["user_net_yr"]
        assert by_key["armada_v2_yr3"]["user_net_yr"] > by_key["armada_v1"]["user_net_yr"]
        assert by_key["armada_v2_yr3"]["treasury_net_yr"] > by_key["pp_v2"]["treasury_net_yr"]

    # Rebates disabled produces exact 0 rebates
    res_noreb = evaluate_comparative(data, V2Levers(rebates_enabled=False))
    assert res_noreb["m36_rebate_coverage_pct"] == 0.0

    # Illegal states rejected at V2Levers boundary
    for bad in (
        {"asset_mode": "btc"},
        {"strat_lido_weight": 0.5, "strat_aave_weight": 0.5, "strat_hub_weight": 0.5},
        {"default_yield_adoption": 1.2},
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
    for mode in ("eth", "usdc", "blended"):
        res = evaluate_comparative(data, V2Levers(asset_mode=mode))
        by_k = {r["key"]: r for r in res["scorecard"]}
        print(
            f"[{mode:7s}] Armada v2 Yr3: User={by_k['armada_v2_yr3']['user_net_yr']:+11,.0f} Treas={by_k['armada_v2_yr3']['treasury_net_yr']:+10,.0f} | "
            f"v1: User={by_k['armada_v1']['user_net_yr']:+11,.0f} Treas={by_k['armada_v1']['treasury_net_yr']:+10,.0f} | "
            f"Railgun: User={by_k['railgun']['user_net_yr']:+11,.0f} Treas={by_k['railgun']['treasury_net_yr']:+10,.0f} | "
            f"PP v2: User={by_k['pp_v2']['user_net_yr']:+11,.0f} Treas={by_k['pp_v2']['treasury_net_yr']:+10,.0f} | "
            f"overtake PP v2={res['dwell']['overtake_pp2_days']}"
        )
    print("OK: model_v2.py apples-to-apples 4-model tests passed.")
