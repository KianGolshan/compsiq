"""
financial_data.py
Financial data fetching with priority fallback: FMP -> Finnhub -> yfinance.
All functions are async and never raise — always return gracefully.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Optional, Union
import os

import httpx
import yfinance as yf
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

FMP_API_KEY = os.getenv("FMP_API_KEY")
FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY")

FMP_BASE = "https://financialmodelingprep.com/api/v3"
FINNHUB_BASE = "https://finnhub.io/api/v1"


@dataclass
class FinancialData:
    ticker: str
    company_name: str = ""
    market_cap_b: Optional[float] = None
    enterprise_value_b: Optional[float] = None
    ev_revenue_ltm: Optional[float] = None
    ev_ebitda_ltm: Optional[Union[float, str]] = None   # float or "NM"
    revenue_growth_pct: Optional[float] = None
    gross_margin_pct: Optional[float] = None
    ebitda_margin_pct: Optional[float] = None
    rule_of_40: Optional[float] = None
    ev_revenue_ntm: Optional[float] = None
    ev_ebitda_ntm: Optional[Union[float, str]] = None   # float or "NM"
    data_source: str = "unavailable"
    ntm_available: bool = False


def _safe_float(val, multiplier: float = 1.0) -> Optional[float]:
    """Convert a value to float safely, applying optional multiplier."""
    try:
        if val is None or val == "" or val != val:  # NaN check
            return None
        result = float(val) * multiplier
        # Return None for obviously bad values
        if abs(result) > 1e15:
            return None
        return result
    except (TypeError, ValueError):
        return None


def _calc_rule_of_40(growth_pct: Optional[float], ebitda_margin: Optional[float]) -> Optional[float]:
    if growth_pct is not None and ebitda_margin is not None:
        return round(growth_pct + ebitda_margin, 1)
    return None


# ---------------------------------------------------------------------------
# FMP helpers
# ---------------------------------------------------------------------------

async def _fetch_fmp(client: httpx.AsyncClient, endpoint: str, params: dict = None) -> Optional[dict | list]:
    if not FMP_API_KEY:
        return None
    try:
        p = {"apikey": FMP_API_KEY}
        if params:
            p.update(params)
        resp = await client.get(f"{FMP_BASE}/{endpoint}", params=p, timeout=10.0)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list) and len(data) > 0:
            return data[0]
        if isinstance(data, dict) and data:
            return data
        return None
    except Exception as e:
        logger.debug(f"FMP fetch failed for {endpoint}: {e}")
        return None


async def _fetch_fmp_ticker(ticker: str) -> Optional[FinancialData]:
    """Fetch LTM financials, EV, and profile from FMP."""
    if not FMP_API_KEY:
        return None

    async with httpx.AsyncClient() as client:
        metrics, ev_data, profile = await asyncio.gather(
            _fetch_fmp(client, f"key-metrics/{ticker}", {"limit": "1"}),
            _fetch_fmp(client, f"enterprise-values/{ticker}", {"limit": "1"}),
            _fetch_fmp(client, f"profile/{ticker}"),
            return_exceptions=True,
        )

    # Treat exceptions as None
    if isinstance(metrics, Exception):
        metrics = None
    if isinstance(ev_data, Exception):
        ev_data = None
    if isinstance(profile, Exception):
        profile = None

    if not metrics and not ev_data:
        return None

    ev_b = _safe_float(
        (ev_data or {}).get("enterpriseValue") or (metrics or {}).get("enterpriseValue"),
        1e-9,
    )
    mc_b = _safe_float(
        (ev_data or {}).get("marketCapitalization") or (profile or {}).get("mktCap"),
        1e-9,
    )

    ev_rev = _safe_float((metrics or {}).get("evToSales"))
    raw_ev_ebitda = _safe_float((metrics or {}).get("evToOperatingCashFlow"))
    # FMP key-metrics uses evToEbitda directly if available
    ev_ebitda_raw = _safe_float((metrics or {}).get("evToEbitda") or (metrics or {}).get("enterpriseValueMultiple"))

    ebitda_margin = _safe_float((metrics or {}).get("netIncomeEBITDAMargin") or (metrics or {}).get("operatingProfitMargin"))
    gross_margin = _safe_float((profile or {}).get("grossMarginTTM") or (metrics or {}).get("grossProfitMargin"))
    rev_growth = _safe_float((metrics or {}).get("revenueGrowth"), 100.0) if (metrics or {}).get("revenueGrowth") else None

    # Determine if EV/EBITDA is meaningful
    if ev_ebitda_raw is not None and ev_ebitda_raw <= 0:
        ev_ebitda_val: Union[float, str] = "NM"
    else:
        ev_ebitda_val = ev_ebitda_raw

    company_name = ""
    if isinstance(profile, dict):
        company_name = profile.get("companyName") or profile.get("name") or ""

    fd = FinancialData(
        ticker=ticker,
        company_name=company_name,
        market_cap_b=mc_b,
        enterprise_value_b=ev_b,
        ev_revenue_ltm=ev_rev,
        ev_ebitda_ltm=ev_ebitda_val,
        revenue_growth_pct=rev_growth,
        gross_margin_pct=gross_margin,
        ebitda_margin_pct=ebitda_margin,
        data_source="FMP",
    )
    fd.rule_of_40 = _calc_rule_of_40(fd.revenue_growth_pct, fd.ebitda_margin_pct)
    return fd if (ev_b or mc_b or ev_rev) else None


# ---------------------------------------------------------------------------
# Finnhub helpers (NTM estimates)
# ---------------------------------------------------------------------------

async def _fetch_finnhub_ntm(ticker: str) -> tuple[Optional[float], Optional[float]]:
    """Return (ev_revenue_ntm, ev_ebitda_ntm) using Finnhub estimates."""
    if not FINNHUB_API_KEY:
        return None, None

    try:
        async with httpx.AsyncClient() as client:
            rev_resp, ebitda_resp = await asyncio.gather(
                client.get(
                    f"{FINNHUB_BASE}/stock/revenue-estimate",
                    params={"symbol": ticker, "freq": "annual", "token": FINNHUB_API_KEY},
                    timeout=8.0,
                ),
                client.get(
                    f"{FINNHUB_BASE}/stock/ebitda-estimate",
                    params={"symbol": ticker, "freq": "annual", "token": FINNHUB_API_KEY},
                    timeout=8.0,
                ),
                return_exceptions=True,
            )

        rev_ntm = None
        ebitda_ntm = None

        if not isinstance(rev_resp, Exception) and rev_resp.status_code == 200:
            rev_data = rev_resp.json()
            estimates = rev_data.get("data") or []
            if estimates:
                # Take the first future estimate
                rev_ntm = _safe_float(estimates[0].get("revenueAvg") or estimates[0].get("revenue"))

        if not isinstance(ebitda_resp, Exception) and ebitda_resp.status_code == 200:
            eb_data = ebitda_resp.json()
            estimates = eb_data.get("data") or []
            if estimates:
                ebitda_ntm = _safe_float(estimates[0].get("ebitdaAvg") or estimates[0].get("ebitda"))

        return rev_ntm, ebitda_ntm

    except Exception as e:
        logger.debug(f"Finnhub NTM fetch failed for {ticker}: {e}")
        return None, None


def _calc_ntm_multiples(
    ev_b: Optional[float],
    rev_ntm: Optional[float],
    ebitda_ntm: Optional[float],
) -> tuple[Optional[float], Optional[Union[float, str]]]:
    """Given EV in billions and NTM figures (in raw dollars), return multiples."""
    if ev_b is None:
        return None, None

    ev_val = ev_b * 1e9  # convert back to dollars

    ntm_ev_rev = None
    if rev_ntm and rev_ntm > 0:
        ntm_ev_rev = round(ev_val / rev_ntm, 2)

    ntm_ev_ebitda: Optional[Union[float, str]] = None
    if ebitda_ntm is not None:
        if ebitda_ntm <= 0:
            ntm_ev_ebitda = "NM"
        else:
            ntm_ev_ebitda = round(ev_val / ebitda_ntm, 2)

    return ntm_ev_rev, ntm_ev_ebitda


# ---------------------------------------------------------------------------
# yfinance fallback
# ---------------------------------------------------------------------------

async def _fetch_yfinance(ticker: str) -> Optional[FinancialData]:
    """Synchronous yfinance wrapped in asyncio executor."""
    loop = asyncio.get_event_loop()
    try:
        fd = await loop.run_in_executor(None, _yfinance_sync, ticker)
        return fd
    except Exception as e:
        logger.debug(f"yfinance async wrapper failed for {ticker}: {e}")
        return None


def _yfinance_sync(ticker: str) -> Optional[FinancialData]:
    try:
        stock = yf.Ticker(ticker)
        info = stock.info or {}

        mc_b = _safe_float(info.get("marketCap"), 1e-9)
        ev_b = _safe_float(info.get("enterpriseValue"), 1e-9)

        ev_rev = _safe_float(info.get("enterpriseToRevenue"))
        ev_ebitda_raw = _safe_float(info.get("enterpriseToEbitda"))

        if ev_ebitda_raw is not None and ev_ebitda_raw <= 0:
            ev_ebitda_val: Union[float, str] = "NM"
        else:
            ev_ebitda_val = ev_ebitda_raw

        gross_margin = _safe_float(info.get("grossMargins"), 100.0)
        ebitda_margin = _safe_float(info.get("ebitdaMargins"), 100.0)
        rev_growth = _safe_float(info.get("revenueGrowth"), 100.0)

        company_name = info.get("longName") or info.get("shortName") or ticker

        if not (mc_b or ev_b or ev_rev):
            return None

        fd = FinancialData(
            ticker=ticker,
            company_name=company_name,
            market_cap_b=mc_b,
            enterprise_value_b=ev_b,
            ev_revenue_ltm=ev_rev,
            ev_ebitda_ltm=ev_ebitda_val,
            revenue_growth_pct=rev_growth,
            gross_margin_pct=gross_margin,
            ebitda_margin_pct=ebitda_margin,
            data_source="yfinance",
        )
        fd.rule_of_40 = _calc_rule_of_40(fd.revenue_growth_pct, fd.ebitda_margin_pct)
        return fd
    except Exception as e:
        logger.debug(f"yfinance sync failed for {ticker}: {e}")
        return None


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def fetch_single(ticker: str) -> FinancialData:
    """
    Fetch financial data for a single ticker using FMP -> Finnhub -> yfinance fallback.
    Never raises — always returns a FinancialData object.
    """
    ticker = ticker.upper().strip()

    # --- Source 1: FMP ---
    fd = None
    try:
        fd = await _fetch_fmp_ticker(ticker)
    except Exception as e:
        logger.warning(f"FMP failed for {ticker}: {e}")

    # --- Source 2 / 3: Supplement or replace with yfinance ---
    if fd is None:
        try:
            fd = await _fetch_yfinance(ticker)
            if fd:
                logger.info(f"{ticker}: using yfinance (FMP unavailable)")
        except Exception as e:
            logger.warning(f"yfinance failed for {ticker}: {e}")

    # --- NTM data from Finnhub ---
    if fd is not None:
        try:
            rev_ntm, ebitda_ntm = await _fetch_finnhub_ntm(ticker)
            ntm_ev_rev, ntm_ev_ebitda = _calc_ntm_multiples(fd.enterprise_value_b, rev_ntm, ebitda_ntm)
            if ntm_ev_rev is not None or ntm_ev_ebitda is not None:
                fd.ev_revenue_ntm = ntm_ev_rev
                fd.ev_ebitda_ntm = ntm_ev_ebitda
                fd.ntm_available = True
                if fd.data_source == "FMP":
                    fd.data_source = "Mixed"
                logger.debug(f"{ticker}: NTM data from Finnhub — Rev NTM: {ntm_ev_rev}, EBITDA NTM: {ntm_ev_ebitda}")
        except Exception as e:
            logger.debug(f"Finnhub NTM supplement failed for {ticker}: {e}")

    # --- All sources failed ---
    if fd is None:
        logger.warning(f"{ticker}: all data sources failed — returning empty FinancialData")
        fd = FinancialData(ticker=ticker, data_source="unavailable")

    logger.info(f"{ticker}: final data_source={fd.data_source}")
    return fd


async def fetch_all(tickers: list[str]) -> dict[str, FinancialData]:
    """
    Fetch financial data for all tickers concurrently.
    Returns dict keyed by uppercase ticker.
    """
    results = await asyncio.gather(*[fetch_single(t) for t in tickers], return_exceptions=True)

    output: dict[str, FinancialData] = {}
    for ticker, result in zip(tickers, results):
        ticker_upper = ticker.upper().strip()
        if isinstance(result, Exception):
            logger.warning(f"fetch_single raised for {ticker_upper}: {result}")
            output[ticker_upper] = FinancialData(ticker=ticker_upper, data_source="unavailable")
        else:
            output[ticker_upper] = result

    return output
