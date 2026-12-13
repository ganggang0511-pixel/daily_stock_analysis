# -*- coding: utf-8 -*-
"""Tonghuashun (Hithink Finance) fundamental adapter, fail-open.

Reads HITHINK_FINANCE_API_KEY from the environment. Never raises to caller.
Supplies valuation (PE/PB/PS) and financial indicators (growth/profitability)
that free Tushare/AkShare routes often miss.
"""
from __future__ import annotations

import json
import logging
import os
import urllib.request
from datetime import date
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)
_BASE = "https://fuyao.aicubes.cn"


def _thscode(stock_code: str) -> str:
    code = str(stock_code).strip().upper().split(".")[0]
    code = code[2:] if code[:2] in ("SH", "SZ", "BJ") else code
    if code.startswith(("6", "9")):
        return f"{code}.SH"
    if code.startswith(("4", "8")):
        return f"{code}.BJ"
    return f"{code}.SZ"


def _get(path: str, key: str) -> Optional[Dict[str, Any]]:
    for _ in range(2):
        try:
            req = urllib.request.Request(_BASE + path, headers={"X-api-key": key})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data if data.get("code") == 0 else None
        except Exception as exc:  # fail-open, one retry for transient disconnects
            logger.debug("[hithink] %s failed: %s", path, exc)
    return None


def _f(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class HithinkFundamentalAdapter:
    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or os.environ.get("HITHINK_FINANCE_API_KEY", "").strip()

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def get_valuation(self, stock_code: str) -> Dict[str, Any]:
        if not self.enabled:
            return {}
        data = _get(f"/api/a-share/valuations/snapshot?thscodes={_thscode(stock_code)}", self.api_key)
        items = ((data or {}).get("data") or {}).get("item") or []
        if not items:
            return {}
        it = items[0]
        return {
            "pe_ratio": _f(it.get("pe_ttm")),
            "pb_ratio": _f(it.get("pb_mrq")),
            "ps_ttm": _f(it.get("ps_ttm")),
            "pcf_ttm": _f(it.get("pcf_ttm")),
            "name": it.get("name"),
        }

    def get_fundamental_bundle(self, stock_code: str) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "status": "not_supported",
            "growth": {},
            "earnings": {},
            "institution": {},
            "source_chain": [],
            "errors": [],
        }
        if not self.enabled:
            result["errors"].append("HITHINK_FINANCE_API_KEY not configured")
            return result
        today = date.today()
        # Latest likely report period, walking back if empty.
        periods = []
        for year in (today.year, today.year - 1):
            for q in (4, 3, 2, 1):
                periods.append(f"{year}-{q}")
        indicators: Dict[str, Optional[float]] = {}
        report = None
        for period in periods:
            data = _get(
                f"/api/a-share/financials/indicators?thscode={_thscode(stock_code)}&report={period}",
                self.api_key,
            )
            abilities = ((data or {}).get("data") or {}).get("abilities") or []
            found = {}
            for ability in abilities:
                for ind in ability.get("indicators") or []:
                    found[ind.get("index_id")] = _f(ind.get("value"))
            if any(v is not None for v in found.values()):
                indicators, report = found, period
                break
        if not indicators:
            result["errors"].append("hithink financial indicators empty")
            return result
        growth = {
            "revenue_yoy": indicators.get("calculate_operating_income_yoy_growth_ratio"),
            "net_profit_yoy": indicators.get("calculate_parent_holder_net_profit_yoy_growth_ratio"),
            "roe": indicators.get("index_deduct_weighted_avg_roe"),
            "gross_margin": indicators.get("sale_gross_margin"),
        }
        result["growth"] = {k: v for k, v in growth.items() if v is not None}
        result["earnings"] = {
            "financial_report": {
                "report_date": report,
                "roe": growth["roe"],
                "gross_margin": growth["gross_margin"],
                "revenue_yoy": growth["revenue_yoy"],
                "net_profit_yoy": growth["net_profit_yoy"],
                "source": "hithink_finance",
            }
        }
        result["status"] = "partial" if result["growth"] else "not_supported"
        result["source_chain"] = [{"provider": "hithink_finance", "result": result["status"]}]
        return result
