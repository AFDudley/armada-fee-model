#!/usr/bin/env python3
"""Extract the Armada fee model Google Sheet (.xlsx) into canonical data.json.

Single source of sheet data for both the Jupyter/Voilà notebook and the
browser-native Pyodide SPA. Preserves exact raw tables, metadata, comments,
and cached reference values for automated formula parity verification.
"""

from __future__ import annotations

import datetime
import json
import sys
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

DEFAULT_SHEET_ID = "1adeKHXRMUu5RU7BWUQt1v36AEw3yR0HJHAbIQhU4zF8"
DEFAULT_EXPORT_URL = (
    f"https://docs.google.com/spreadsheets/d/{DEFAULT_SHEET_ID}/export?format=xlsx"
)

NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


def excel_serial_to_iso(serial: float) -> str:
    base = datetime.date(1899, 12, 30)
    return (base + datetime.timedelta(days=int(round(serial)))).isoformat()


def _parse_shared_strings(z: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    root = ET.fromstring(z.read("xl/sharedStrings.xml"))
    return [
        "".join(t.text or "" for t in si.findall(".//m:t", NS))
        for si in root.findall("m:si", NS)
    ]


def _col_letters(ref: str) -> str:
    return "".join(ch for ch in ref if ch.isalpha())


def _row_num(ref: str) -> int:
    return int("".join(ch for ch in ref if ch.isdigit()))


def _read_sheet_cells(
    z: zipfile.ZipFile, target: str, shared_strings: list[str]
) -> dict[tuple[int, str], Any]:
    root = ET.fromstring(z.read(target))
    cells: dict[tuple[int, str], Any] = {}
    for c in root.findall(".//m:sheetData/m:row/m:c", NS):
        ref = c.attrib.get("r", "")
        if not ref:
            continue
        t = c.attrib.get("t", "")
        v = c.find("m:v", NS)
        is_el = c.find("m:is", NS)
        if t == "s" and v is not None and v.text is not None:
            val: Any = shared_strings[int(v.text)]
        elif t == "inlineStr" and is_el is not None:
            val = "".join(x.text or "" for x in is_el.findall(".//m:t", NS))
        elif t == "str" and v is not None:
            val = v.text or ""
        elif t == "b" and v is not None:
            val = v.text == "1"
        elif v is not None and v.text is not None:
            try:
                val = float(v.text)
            except ValueError:
                val = v.text
        else:
            continue
        cells[(_row_num(ref), _col_letters(ref))] = val
    return cells


def _num(cells: dict[tuple[int, str], Any], row: int, col: str) -> float | None:
    v = cells.get((row, col))
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return None


def _text(cells: dict[tuple[int, str], Any], row: int, col: str) -> str:
    v = cells.get((row, col))
    return "" if v is None else str(v)


def extract_xlsx(xlsx_path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(xlsx_path) as z:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rel_map = {el.attrib["Id"]: el.attrib["Target"] for el in rels}
        ss = _parse_shared_strings(z)

        sheet_cells: dict[str, dict[tuple[int, str], Any]] = {}
        for sh in wb.findall(".//m:sheet", NS):
            name = sh.attrib["name"]
            rid = sh.attrib[
                "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
            ]
            target = rel_map[rid]
            if not target.startswith("xl/"):
                target = "xl/" + target.lstrip("/")
            sheet_cells[name] = _read_sheet_cells(z, target, ss)

        comments: dict[str, str] = {}
        if "xl/comments1.xml" in z.namelist():
            croot = ET.fromstring(z.read("xl/comments1.xml"))
            for cm in croot.findall(".//m:comment", NS):
                ref = cm.attrib.get("ref", "")
                txt = "".join(t.text or "" for t in cm.findall(".//m:t", NS))
                if ref:
                    comments[ref] = txt

    # Read me
    rm = sheet_cells["Read me"]
    readme = {
        "title": _text(rm, 1, "A"),
        "subtitle": _text(rm, 2, "A"),
        "tabs": [_text(rm, r, "A") for r in range(5, 10) if _text(rm, r, "A")],
        "method": [_text(rm, r, "A") for r in range(12, 20) if _text(rm, r, "A")],
        "caveats": [_text(rm, r, "A") for r in range(22, 28) if _text(rm, r, "A")],
        "data_pulled": [_text(rm, r, "A") for r in range(30, 32) if _text(rm, r, "A")],
    }

    # Railgun monthly (rows 4..58)
    rg = sheet_cells["Railgun monthly"]
    railgun_monthly = []
    for r in range(4, 100):
        serial = _num(rg, r, "A")
        if serial is None:
            break
        railgun_monthly.append(
            {
                "month": excel_serial_to_iso(serial),
                "label": _text(rg, r, "B"),
                "shields": _num(rg, r, "C") or 0.0,
                "shield_volume_usd": _num(rg, r, "D") or 0.0,
                "unshields": _num(rg, r, "E") or 0.0,
                "unshield_volume_usd": _num(rg, r, "F") or 0.0,
                "shield_fees_usd": _num(rg, r, "G") or 0.0,
                "unshield_fees_usd": _num(rg, r, "H") or 0.0,
                "round_trip_txs": _num(rg, r, "L") or 0.0,
                "round_trip_volume_usd": _num(rg, r, "M") or 0.0,
                "round_trip_fees_usd": _num(rg, r, "N") or 0.0,
                "private_internal_txs": _num(rg, r, "P"),
                "avg_tvl_usd": _num(rg, r, "Q") or 0.0,
                "defillama_fees_all_chains_usd": _num(rg, r, "S"),
                "priced_share": _num(rg, r, "T"),
                "round_trip_shield_volume_usd": _num(rg, r, "U") or 0.0,
                "round_trip_unshield_volume_usd": _num(rg, r, "V") or 0.0,
            }
        )

    # PP v1 monthly (rows 4..24)
    p1 = sheet_cells["PP v1 monthly"]
    pp_v1_monthly = []
    for r in range(4, 100):
        serial = _num(p1, r, "A")
        if serial is None:
            break
        pp_v1_monthly.append(
            {
                "month": excel_serial_to_iso(serial),
                "label": _text(p1, r, "B"),
                "deposits": _num(p1, r, "C") or 0.0,
                "deposit_volume_usd": _num(p1, r, "D") or 0.0,
                "avg_vetting_fee_bps": _num(p1, r, "E") or 0.0,
                "vetting_fees_usd": _num(p1, r, "F") or 0.0,
                "withdrawals": _num(p1, r, "G") or 0.0,
                "withdrawal_volume_usd": _num(p1, r, "H") or 0.0,
                "relayed_withdrawals": _num(p1, r, "I") or 0.0,
                "relayer_fees_usd": _num(p1, r, "J") or 0.0,
                "ragequits": _num(p1, r, "K") or 0.0,
                "ragequit_volume_usd": _num(p1, r, "L") or 0.0,
                "avg_tvl_usd": _num(p1, r, "M") or 0.0,
                "defillama_vetting_revenue_usd": _num(p1, r, "O"),
            }
        )

    # PP v2 weekly (rows 4..16) + wrappers (rows 4..6, cols Q..W)
    p2 = sheet_cells["PP v2 weekly"]
    pp_v2_weekly = []
    for r in range(4, 100):
        serial = _num(p2, r, "A")
        if serial is None:
            break
        pp_v2_weekly.append(
            {
                "week": excel_serial_to_iso(serial),
                "label": _text(p2, r, "B"),
                "deposits": _num(p2, r, "C") or 0.0,
                "deposit_volume_usd": _num(p2, r, "D") or 0.0,
                "withdrawals": _num(p2, r, "E") or 0.0,
                "withdrawal_volume_usd": _num(p2, r, "F") or 0.0,
                "swaps": _num(p2, r, "G") or 0.0,
                "ragequits": _num(p2, r, "H") or 0.0,
                "vetting_fees_usd": _num(p2, r, "I") or 0.0,
                "relayer_fees_usd": _num(p2, r, "J") or 0.0,
                "relayed_txs": _num(p2, r, "K") or 0.0,
                "avg_tvl_usd": _num(p2, r, "L") or 0.0,
                "ragequit_volume_usd": _num(p2, r, "M") or 0.0,
                "private_internal_txs": _num(p2, r, "N") or 0.0,
                "round_trip_volume_usd": _num(p2, r, "O") or 0.0,
            }
        )

    pp_v2_wrappers = []
    for r in range(4, 7):
        pp_v2_wrappers.append(
            {
                "wrapper": _text(p2, r, "Q"),
                "tvl_units": _num(p2, r, "R") or 0.0,
                "price_usd": _num(p2, r, "S") or 0.0,
                "fees_owed_plus_claimed_units": _num(p2, r, "U") or 0.0,
                "fee_bps": _num(p2, r, "W") or 0.0,
            }
        )

    # Aave rates (rows 4..49)
    aa = sheet_cells["Aave rates"]
    aave_rates = []
    for r in range(4, 200):
        serial = _num(aa, r, "A")
        if serial is None:
            break
        aave_rates.append(
            {
                "month": excel_serial_to_iso(serial),
                "label": _text(aa, r, "B"),
                "usdc_apy": _num(aa, r, "C") or 0.0,
                "usdt_apy": _num(aa, r, "D") or 0.0,
                "weth_apy": _num(aa, r, "E") or 0.0,
            }
        )

    # Ideas metadata + default inputs (rows 5..16)
    id_sheet = sheet_cells["Ideas"]
    idea_keys = [
        "float_yield_split",
        "keep_idle_float",
        "integrator_licence_tiers",
        "rebates_for_tvl",
        "business_payouts",
        "relayer_margin",
        "private_order_flow_rebates",
        "disclosure_audit_product",
        "spoke_deployment_deals",
        "free_allowance_10k",
        "deposit_volume_discount",
        "progressive_deposit_fee",
    ]
    ideas = []
    for idx, r in enumerate(range(5, 17)):
        ideas.append(
            {
                "key": idea_keys[idx],
                "sheet_num": int(_num(id_sheet, r, "A") or (idx + 1)),
                "idea": _text(id_sheet, r, "B"),
                "who_pays": _text(id_sheet, r, "C"),
                "how_it_works": _text(id_sheet, r, "D"),
                "assumptions_label": _text(id_sheet, r, "E"),
                "default_value_1": _num(id_sheet, r, "F"),
                "default_value_2": (
                    None
                    if idea_keys[idx]
                    in ("deposit_volume_discount", "progressive_deposit_fee")
                    else _num(id_sheet, r, "G")
                ),
                "privacy_check": _text(id_sheet, r, "J"),
                "evidence": _text(id_sheet, r, "K"),
                "verdict": _text(id_sheet, r, "L"),
            }
        )

    # Default levers from Baselines + Armada model
    bl = sheet_cells["Baselines"]
    am = sheet_cells["Armada model"]
    defaults = {
        "window_start": excel_serial_to_iso(_num(bl, 4, "B") or 45992.0),
        "window_end_month": excel_serial_to_iso(_num(bl, 5, "B") or 46327.0),
        "data_end_date": excel_serial_to_iso(_num(bl, 6, "B") or 46353.0),
        "railgun_internal_start": excel_serial_to_iso(_num(bl, 8, "B") or 46143.0),
        "railgun_internal_end_month": excel_serial_to_iso(_num(bl, 9, "B") or 46296.0),
        "pp_v2_window_start": excel_serial_to_iso(_num(bl, 10, "B") or 46314.0),
        "railgun_protocol_fee_bps": _num(bl, 11, "B") or 25.0,
        "model_tvl_usd": _num(am, 3, "B") or 1e9,
        "activity_profile": int(_num(am, 4, "B") or 1),
        "custom_inflow_turnover": _num(am, 5, "B") or 3.0,
        "custom_internal_txs_per_1m_month": _num(am, 6, "B") or 150.0,
        "custom_edge_txs_per_1m_month": _num(am, 7, "B") or 40.0,
        "aave_usdc_apy": _num(am, 12, "B") or aave_rates[-1]["usdc_apy"],
        "yield_opt_in_share": _num(am, 13, "B") or 0.30,
        "s1_shield_fee_bps": _num(am, 14, "B") or 50.0,
        "s1_s2_yield_fee": _num(am, 15, "B") or 0.15,
        "s2_internal_tx_fee_usd": _num(am, 16, "B") or 0.50,
        "s3_yield_take": _num(am, 17, "B") or 0.20,
        "s3_s4_aave_deploy_share": _num(am, 18, "B") or 1.0,
        "s4_edge_fee_bps": _num(am, 19, "B") or 10.0,
        "s4_internal_tx_fee_usd": _num(am, 20, "B") or 0.25,
        "s4_yield_take": _num(am, 21, "B") or 0.15,
        "wind_down_threshold_usd": _num(am, 22, "B") or 10000.0,
    }

    # Cached reference values from the workbook for parity verification
    dw = sheet_cells["Dwell & yield"]
    reference_checks = {
        "baselines": {
            "days_in_window": _num(bl, 7, "B"),
            "pp_v2_days_in_window": _num(bl, 12, "B"),
            "railgun": {
                "avg_tvl_usd": _num(bl, 16, "B"),
                "inflow_volume_usd": _num(bl, 17, "B"),
                "outflow_volume_usd": _num(bl, 18, "B"),
                "annual_inflow_turnover": _num(bl, 19, "B"),
                "protocol_revenue_usd": _num(bl, 20, "B"),
                "entry_exit_fees_usd": _num(bl, 21, "B"),
                "round_trip_fees_usd": _num(bl, 22, "B"),
                "annualised_revenue_usd": _num(bl, 24, "B"),
                "take_rate_on_tvl": _num(bl, 25, "B"),
                "revenue_per_inflow_bps": _num(bl, 26, "B"),
                "avg_days_in_pool": _num(bl, 30, "B"),
                "inflow_txs_per_month": _num(bl, 31, "B"),
                "edge_txs_per_month": _num(bl, 32, "B"),
                "private_internal_txs_per_month": _num(bl, 33, "B"),
                "private_internal_txs_per_1m_tvl_month": _num(bl, 34, "B"),
                "edge_txs_per_1m_tvl_month": _num(bl, 35, "B"),
                "internal_txs_per_inflow_tx": _num(bl, 36, "B"),
                "round_trip_volume_multiple_annual": _num(bl, 37, "B"),
                "operator_income_annualised_usd": _num(bl, 38, "B"),
            },
            "pp_v1": {
                "avg_tvl_usd": _num(bl, 16, "C"),
                "inflow_volume_usd": _num(bl, 17, "C"),
                "outflow_volume_usd": _num(bl, 18, "C"),
                "annual_inflow_turnover": _num(bl, 19, "C"),
                "protocol_revenue_usd": _num(bl, 20, "C"),
                "annualised_revenue_usd": _num(bl, 24, "C"),
                "take_rate_on_tvl": _num(bl, 25, "C"),
                "revenue_per_inflow_bps": _num(bl, 26, "C"),
                "relayer_fees_usd": _num(bl, 27, "C"),
                "relayed_txs": _num(bl, 28, "C"),
                "avg_relayer_fee_per_tx_usd": _num(bl, 29, "C"),
                "avg_days_in_pool": _num(bl, 30, "C"),
                "inflow_txs_per_month": _num(bl, 31, "C"),
                "edge_txs_per_month": _num(bl, 32, "C"),
                "edge_txs_per_1m_tvl_month": _num(bl, 35, "C"),
                "operator_income_annualised_usd": _num(bl, 38, "C"),
            },
            "pp_v2": {
                "avg_tvl_usd": _num(bl, 16, "D"),
                "inflow_volume_usd": _num(bl, 17, "D"),
                "outflow_volume_usd": _num(bl, 18, "D"),
                "annual_inflow_turnover": _num(bl, 19, "D"),
                "protocol_revenue_usd": _num(bl, 20, "D"),
                "yield_fee_usd": _num(bl, 23, "D"),
                "annualised_revenue_usd": _num(bl, 24, "D"),
                "take_rate_on_tvl": _num(bl, 25, "D"),
                "revenue_per_inflow_bps": _num(bl, 26, "D"),
                "relayer_fees_usd": _num(bl, 27, "D"),
                "relayed_txs": _num(bl, 28, "D"),
                "avg_relayer_fee_per_tx_usd": _num(bl, 29, "D"),
                "avg_days_in_pool": _num(bl, 30, "D"),
                "inflow_txs_per_month": _num(bl, 31, "D"),
                "edge_txs_per_month": _num(bl, 32, "D"),
                "private_internal_txs_per_month": _num(bl, 33, "D"),
                "private_internal_txs_per_1m_tvl_month": _num(bl, 34, "D"),
                "edge_txs_per_1m_tvl_month": _num(bl, 35, "D"),
                "internal_txs_per_inflow_tx": _num(bl, 36, "D"),
                "round_trip_volume_multiple_annual": _num(bl, 37, "D"),
                "operator_income_annualised_usd": _num(bl, 38, "D"),
            },
        },
        "armada_scenarios": {
            "S1": _num(am, 30, "E"),
            "S2": _num(am, 31, "E"),
            "S3": _num(am, 32, "E"),
            "S4": _num(am, 33, "E"),
            "breakeven_internal_tx_fee_usd": _num(am, 35, "B"),
            "breakeven_yield_take": _num(am, 36, "B"),
            "breakeven_internal_txs_per_1m_month": _num(am, 37, "B"),
        },
        "ideas_revenue_usd": {
            idea_keys[idx]: _num(id_sheet, r, "H")
            for idx, r in enumerate(range(5, 17))
        },
        "dwell": {
            "railgun_yield_per_1k": _num(dw, 8, "B"),
            "pp_v1_yield_per_1k": _num(dw, 8, "C"),
            "pp_v2_yield_per_1k": _num(dw, 8, "D"),
            "armada_yield_per_1k": _num(dw, 8, "E"),
            "armada_edge_fee_days_of_yield": _num(dw, 13, "E"),
            "pp_v2_gross_aave_yield_usd": _num(dw, 17, "B"),
            "pp_v2_paid_to_users_usd": _num(dw, 18, "B"),
            "pp_v2_kept_by_0xbow_usd": _num(dw, 19, "B"),
            "pp_v2_total_relayer_fees_usd": _num(dw, 20, "B"),
        },
    }

    return {
        "source": {
            "sheet_id": DEFAULT_SHEET_ID,
            "sheet_url": f"https://docs.google.com/spreadsheets/d/{DEFAULT_SHEET_ID}/edit?usp=sharing",
            "extracted_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "comments": comments,
        },
        "readme": readme,
        "defaults": defaults,
        "tvl_sensitivity_grid_usd": [1e6, 5e6, 1e7, 2.5e7, 5e7, 1e8],
        "railgun_monthly": railgun_monthly,
        "pp_v1_monthly": pp_v1_monthly,
        "pp_v2_weekly": pp_v2_weekly,
        "pp_v2_wrappers": pp_v2_wrappers,
        "aave_rates": aave_rates,
        "ideas": ideas,
        "reference_checks": reference_checks,
    }


def main(argv: list[str]) -> int:
    out_path = Path(__file__).resolve().parent / "content" / "data.json"
    if len(argv) >= 2 and argv[1] != "--fetch":
        xlsx_path = Path(argv[1])
    else:
        xlsx_path = Path("/tmp/armada-fee-model.xlsx")
        req = urllib.request.Request(
            DEFAULT_EXPORT_URL, headers={"User-Agent": "armada-fee-model-extractor"}
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            xlsx_path.write_bytes(resp.read())

    data = extract_xlsx(xlsx_path)
    out_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path} ({out_path.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
