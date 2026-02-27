"""
main.py
FastAPI backend for CompsIQ — AI-powered public comparable finder.
Async orchestration of Claude AI, SEC EDGAR search, and financial data fetching.
"""

import asyncio
import logging
import os
import uuid
from datetime import datetime
from typing import Any, Optional, Union

import numpy as np
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

load_dotenv()

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("compsiq")

# ---------------------------------------------------------------------------
# Startup key check
# ---------------------------------------------------------------------------

def _check_env_keys():
    keys = {
        "ANTHROPIC_API_KEY": os.getenv("ANTHROPIC_API_KEY"),
        "FMP_API_KEY": os.getenv("FMP_API_KEY"),
        "FINNHUB_API_KEY": os.getenv("FINNHUB_API_KEY"),
    }
    logger.info("=" * 50)
    logger.info("CompsIQ API Key Status:")
    for name, val in keys.items():
        status = "✅ PRESENT" if val else "❌ MISSING"
        logger.info(f"  {name}: {status}")
    logger.info("  SEC EDGAR EFTS: ✅ No key required")
    logger.info("  yfinance:       ✅ No key required")
    logger.info("  edgartools:     ✅ No key required")
    logger.info("=" * 50)


# ---------------------------------------------------------------------------
# In-memory session store
# ---------------------------------------------------------------------------

sessions: dict[str, dict] = {}           # session_id -> full analysis result
session_status: dict[str, dict] = {}     # session_id -> status updates


# ---------------------------------------------------------------------------
# Request/Response models
# ---------------------------------------------------------------------------

class IntakeForm(BaseModel):
    company_name: str
    sector: str
    sub_vertical: str = ""
    business_model: str
    geography: list[str] = Field(default_factory=list)
    revenue_ltm: Optional[float] = None
    ebitda_ltm: Optional[float] = None
    revenue_growth_pct: Optional[float] = None
    gross_margin_pct: Optional[float] = None
    growth_stage: str = ""
    description: str = ""


# ---------------------------------------------------------------------------
# Implied valuation calculation
# ---------------------------------------------------------------------------

def _safe_num(vals: list) -> list[float]:
    """Filter to clean numeric values only (no None, no 'NM')."""
    result = []
    for v in vals:
        if v is None or v == "NM":
            continue
        try:
            result.append(float(v))
        except (TypeError, ValueError):
            pass
    return result


def calculate_implied_valuation(
    intake: dict, financial_data_map: dict
) -> dict:
    """Calculate implied EV ranges from comp set multiples."""
    target_revenue = intake.get("revenue_ltm") or 0
    target_ebitda = intake.get("ebitda_ltm") or 0

    fds = list(financial_data_map.values())

    ev_rev_ltm = _safe_num([f.ev_revenue_ltm for f in fds])
    ev_ebitda_ltm = _safe_num([f.ev_ebitda_ltm for f in fds])
    ev_rev_ntm = _safe_num([f.ev_revenue_ntm for f in fds])
    ev_ebitda_ntm = _safe_num([f.ev_ebitda_ntm for f in fds])

    def _stats(vals: list[float]) -> dict:
        if not vals:
            return {"median": None, "mean": None, "p25": None, "p75": None}
        arr = np.array(vals)
        return {
            "median": float(np.median(arr)),
            "mean": float(np.mean(arr)),
            "p25": float(np.percentile(arr, 25)),
            "p75": float(np.percentile(arr, 75)),
        }

    ltm_rev_stats = _stats(ev_rev_ltm)
    ltm_ebitda_stats = _stats(ev_ebitda_ltm)
    ntm_rev_stats = _stats(ev_rev_ntm)

    # Implied EV range (LTM Revenue multiple)
    ev_low = (ltm_rev_stats["p25"] * target_revenue) if ltm_rev_stats["p25"] and target_revenue else None
    ev_high = (ltm_rev_stats["p75"] * target_revenue) if ltm_rev_stats["p75"] and target_revenue else None

    # NTM implied EV range
    ntm_ev_low = (ntm_rev_stats["p25"] * target_revenue) if ntm_rev_stats["p25"] and target_revenue else None
    ntm_ev_high = (ntm_rev_stats["p75"] * target_revenue) if ntm_rev_stats["p75"] and target_revenue else None

    # Outlier sensitivity: identify highest EV/Rev comp
    outlier_ticker = None
    outlier_multiple = None
    median_ex_outlier = None

    if ev_rev_ltm and len(ev_rev_ltm) >= 3:
        # Find which ticker has the highest EV/Rev
        max_val = max(ev_rev_ltm)
        outlier_multiple = max_val
        for ticker, fd in financial_data_map.items():
            if fd.ev_revenue_ltm is not None and abs(float(fd.ev_revenue_ltm) - max_val) < 0.001:
                outlier_ticker = ticker
                break
        trimmed = sorted(ev_rev_ltm)[1:-1]  # remove min and max
        median_ex_outlier = float(np.median(trimmed)) if trimmed else None

    # EV/EBITDA implied
    ev_ebitda_low = None
    ev_ebitda_high = None
    if target_ebitda and target_ebitda > 0 and ltm_ebitda_stats["p25"] is not None:
        ev_ebitda_low = ltm_ebitda_stats["p25"] * target_ebitda
        ev_ebitda_high = ltm_ebitda_stats["p75"] * target_ebitda if ltm_ebitda_stats["p75"] else None

    return {
        "ev_range_low_m": round(ev_low, 1) if ev_low else None,
        "ev_range_high_m": round(ev_high, 1) if ev_high else None,
        "median_ev_revenue_ltm": round(ltm_rev_stats["median"], 2) if ltm_rev_stats["median"] else None,
        "mean_ev_revenue_ltm": round(ltm_rev_stats["mean"], 2) if ltm_rev_stats["mean"] else None,
        "median_ev_ebitda_ltm": round(ltm_ebitda_stats["median"], 2) if ltm_ebitda_stats["median"] else None,
        "p25_ev_revenue": round(ltm_rev_stats["p25"], 2) if ltm_rev_stats["p25"] else None,
        "p75_ev_revenue": round(ltm_rev_stats["p75"], 2) if ltm_rev_stats["p75"] else None,
        "ntm_ev_range_low_m": round(ntm_ev_low, 1) if ntm_ev_low else None,
        "ntm_ev_range_high_m": round(ntm_ev_high, 1) if ntm_ev_high else None,
        "outlier_ticker": outlier_ticker,
        "outlier_multiple": round(outlier_multiple, 2) if outlier_multiple else None,
        "median_ex_outlier": round(median_ex_outlier, 2) if median_ex_outlier else None,
        "ev_ebitda_range_low_m": round(ev_ebitda_low, 1) if ev_ebitda_low else None,
        "ev_ebitda_range_high_m": round(ev_ebitda_high, 1) if ev_ebitda_high else None,
        "comp_set_commentary": "",  # filled in after comps engine result
    }


def calculate_comp_set_stats(financial_data_map: dict, edgar_results: list) -> dict:
    """Cross-validation: how many comps name each other as competitors."""
    fds = list(financial_data_map.values())
    ev_rev_ltm = _safe_num([f.ev_revenue_ltm for f in fds])
    ev_ebitda_ltm = _safe_num([f.ev_ebitda_ltm for f in fds])
    ev_rev_ntm = _safe_num([f.ev_revenue_ntm for f in fds])

    def stat(vals): return {
        "median": float(np.median(vals)) if vals else None,
        "mean": float(np.mean(vals)) if vals else None,
        "p25": float(np.percentile(vals, 25)) if vals else None,
        "p75": float(np.percentile(vals, 75)) if vals else None,
    }

    return {
        **{f"median_ev_revenue": stat(ev_rev_ltm)["median"]},
        **{f"mean_ev_revenue": stat(ev_rev_ltm)["mean"]},
        **{f"p25_ev_revenue": stat(ev_rev_ltm)["p25"]},
        **{f"p75_ev_revenue": stat(ev_rev_ltm)["p75"]},
        "median_ev_ebitda": stat(ev_ebitda_ltm)["median"],
        "cross_validation_count": len(edgar_results),
        "cross_validation_total": len(fds),
    }


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

app = FastAPI(title="CompsIQ", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup_event():
    _check_env_keys()


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def health():
    return {"status": "ok", "timestamp": datetime.utcnow().isoformat()}


@app.get("/api/status/{session_id}")
async def get_status(session_id: str):
    status = session_status.get(session_id)
    if not status:
        raise HTTPException(status_code=404, detail="Session not found")
    return status


def _set_status(session_id: str, step: str, message: str, complete: bool = False):
    if session_id not in session_status:
        session_status[session_id] = {"steps": {}, "complete": False}
    session_status[session_id]["steps"][step] = {
        "message": message,
        "complete": complete,
    }
    if complete and step == "financial_data":
        session_status[session_id]["complete"] = True


@app.post("/api/analyze")
async def analyze(intake: IntakeForm):
    from comps_engine import identify_comps
    from financial_data import fetch_all
    from edgar_search import find_competitor_mentions

    session_id = str(uuid.uuid4())
    intake_dict = intake.model_dump()
    _set_status(session_id, "ai_comps", "Claude is identifying comparable companies...", False)
    _set_status(session_id, "edgar", "Searching SEC EDGAR filings for competitor mentions...", False)
    _set_status(session_id, "financial_data", "Waiting for comp identification...", False)

    # Run AI comps and EDGAR search concurrently
    try:
        comps_task = asyncio.create_task(identify_comps(intake_dict))
        edgar_task = asyncio.create_task(
            find_competitor_mentions(intake.company_name)
        )

        # Wait for both with partial failure handling
        ai_result = None
        edgar_results_raw = []

        try:
            ai_result = await comps_task
            _set_status(
                session_id, "ai_comps",
                f"✅ Claude identified {len(ai_result.comps)} comps",
                True,
            )
        except Exception as e:
            logger.error(f"Comps engine failed: {e}")
            _set_status(session_id, "ai_comps", f"❌ AI comp identification failed: {e}", True)
            raise HTTPException(status_code=500, detail=f"Claude API error: {e}")

        # Fetch financial data for identified comps
        tickers = [c.ticker for c in ai_result.comps]
        _set_status(
            session_id, "financial_data",
            f"Fetching financial data for {len(tickers)} comps...", False,
        )
        financial_data_map = await fetch_all(tickers)
        _set_status(
            session_id, "financial_data",
            f"✅ Financial data loaded ({len(financial_data_map)} tickers)",
            True,
        )

        # Wait for EDGAR results (should already be done by now)
        try:
            edgar_results_raw = await edgar_task
            _set_status(
                session_id, "edgar",
                f"✅ Found {len(edgar_results_raw)} SEC filing mentions",
                True,
            )
        except Exception as e:
            logger.warning(f"EDGAR search failed (non-fatal): {e}")
            _set_status(session_id, "edgar", "⚠ SEC search unavailable (using AI comps only)", True)
            edgar_results_raw = []

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Analysis pipeline failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

    # ---------------------------------------------------------------------------
    # Merge EDGAR results into comps
    # ---------------------------------------------------------------------------
    edgar_tickers = {er.ticker.upper() for er in edgar_results_raw}

    # Determine source for each comp
    comps_out = []
    for comp in ai_result.comps:
        ticker_up = comp.ticker.upper()
        sec_verified = ticker_up in edgar_tickers
        source = "SEC+AI" if sec_verified else "AI"
        fd = financial_data_map.get(ticker_up)

        comps_out.append({
            "ticker": ticker_up,
            "company_name": (fd.company_name if fd and fd.company_name else comp.company_name),
            "similarity_score": comp.similarity_score,
            "similarity_rationale": comp.similarity_rationale,
            "similarity_flags": comp.similarity_flags,
            "caution_note": comp.caution_note,
            "primary_comp": comp.primary_comp,
            "source": source,
            "sec_verified": sec_verified,
            "financial_data": {
                "ticker": fd.ticker if fd else ticker_up,
                "company_name": fd.company_name if fd else "",
                "market_cap_b": fd.market_cap_b if fd else None,
                "enterprise_value_b": fd.enterprise_value_b if fd else None,
                "ev_revenue_ltm": fd.ev_revenue_ltm if fd else None,
                "ev_ebitda_ltm": fd.ev_ebitda_ltm if fd else None,
                "revenue_growth_pct": fd.revenue_growth_pct if fd else None,
                "gross_margin_pct": fd.gross_margin_pct if fd else None,
                "ebitda_margin_pct": fd.ebitda_margin_pct if fd else None,
                "rule_of_40": fd.rule_of_40 if fd else None,
                "ev_revenue_ntm": fd.ev_revenue_ntm if fd else None,
                "ev_ebitda_ntm": fd.ev_ebitda_ntm if fd else None,
                "data_source": fd.data_source if fd else "unavailable",
                "ntm_available": fd.ntm_available if fd else False,
            } if fd else None,
        })

    # Add SEC-only comps not already in AI list
    for er in edgar_results_raw:
        t = er.ticker.upper()
        if t not in {c["ticker"] for c in comps_out}:
            fd = financial_data_map.get(t)
            comps_out.append({
                "ticker": t,
                "company_name": er.company_name,
                "similarity_score": None,
                "similarity_rationale": f"Identified via SEC 10-K filing — {er.company_name} named {intake.company_name} as a direct competitor.",
                "similarity_flags": ["SEC Filing Verified"],
                "caution_note": None,
                "primary_comp": False,
                "source": "SEC_ONLY",
                "sec_verified": True,
                "financial_data": {
                    "ticker": t,
                    "company_name": er.company_name,
                    "market_cap_b": fd.market_cap_b if fd else None,
                    "enterprise_value_b": fd.enterprise_value_b if fd else None,
                    "ev_revenue_ltm": fd.ev_revenue_ltm if fd else None,
                    "ev_ebitda_ltm": fd.ev_ebitda_ltm if fd else None,
                    "revenue_growth_pct": fd.revenue_growth_pct if fd else None,
                    "gross_margin_pct": fd.gross_margin_pct if fd else None,
                    "ebitda_margin_pct": fd.ebitda_margin_pct if fd else None,
                    "rule_of_40": fd.rule_of_40 if fd else None,
                    "ev_revenue_ntm": fd.ev_revenue_ntm if fd else None,
                    "ev_ebitda_ntm": fd.ev_ebitda_ntm if fd else None,
                    "data_source": fd.data_source if fd else "unavailable",
                    "ntm_available": fd.ntm_available if fd else False,
                } if fd else None,
            })

    # ---------------------------------------------------------------------------
    # Implied valuation
    # ---------------------------------------------------------------------------
    implied = calculate_implied_valuation(intake_dict, financial_data_map)
    implied["comp_set_commentary"] = ai_result.comp_set_commentary

    comp_stats = calculate_comp_set_stats(financial_data_map, edgar_results_raw)

    # ---------------------------------------------------------------------------
    # Processing log
    # ---------------------------------------------------------------------------
    processing_log = {
        "comps_source": "Claude claude-sonnet-4-6",
        "edgar_filings_searched": len(edgar_results_raw),
        "edgar_mentions_found": len(edgar_results_raw),
        "financial_data_sources": {
            t: fd.data_source for t, fd in financial_data_map.items()
        },
    }

    edgar_out = [
        {
            "ticker": er.ticker,
            "company_name": er.company_name,
            "cik": er.cik,
            "filing_date": er.filing_date,
            "accession_no": er.accession_no,
            "mention_count": er.mention_count,
            "confirming_quote": er.confirming_quote,
            "confidence": er.confidence,
            "competition_context": er.competition_context,
            "sec_filing_url": er.sec_filing_url,
        }
        for er in edgar_results_raw
    ]

    result = {
        "session_id": session_id,
        "company_name": intake.company_name,
        "analysis_timestamp": datetime.utcnow().isoformat(),
        "comps": comps_out,
        "edgar_results": edgar_out,
        "implied_valuation": implied,
        "comp_set_stats": comp_stats,
        "processing_log": processing_log,
    }

    sessions[session_id] = {"result": result, "intake": intake_dict}
    return JSONResponse(content=result)


# ---------------------------------------------------------------------------
# Add comp manually
# ---------------------------------------------------------------------------

class AddCompRequest(BaseModel):
    query: str  # ticker symbol or company name


async def _resolve_ticker(query: str) -> tuple[str, str]:
    """
    Resolve a user-entered string (ticker or company name) to (ticker, company_name).
    Raises ValueError if nothing can be resolved.
    """
    import httpx
    import yfinance as yf

    query = query.strip()
    fmp_key = os.getenv("FMP_API_KEY")

    # --- Try FMP profile directly (works best for tickers) ---
    if fmp_key and len(query) <= 6 and " " not in query:
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    f"https://financialmodelingprep.com/api/v3/profile/{query.upper()}",
                    params={"apikey": fmp_key},
                    timeout=8.0,
                )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list) and data:
                    p = data[0]
                    return p.get("symbol", query.upper()), p.get("companyName", query.upper())
        except Exception:
            pass

    # --- Try FMP search (handles company names and partial tickers) ---
    if fmp_key:
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    "https://financialmodelingprep.com/api/v3/search",
                    params={"query": query, "limit": "5", "exchange": "NASDAQ,NYSE,AMEX", "apikey": fmp_key},
                    timeout=8.0,
                )
            if resp.status_code == 200:
                results = resp.json()
                if isinstance(results, list) and results:
                    best = results[0]
                    return best.get("symbol", "").upper(), best.get("name", query)
        except Exception:
            pass

    # --- yfinance fallback ---
    loop = asyncio.get_event_loop()
    try:
        ticker_obj = yf.Ticker(query.upper())
        info = await loop.run_in_executor(None, lambda: ticker_obj.info)
        name = info.get("longName") or info.get("shortName")
        if name and info.get("regularMarketPrice"):
            return query.upper(), name
    except Exception:
        pass

    raise ValueError(f'Could not resolve "{query}" to a valid public company ticker. Please use a valid ticker symbol (e.g. MSFT).')


@app.post("/api/add-comp/{session_id}")
async def add_comp(session_id: str, body: AddCompRequest):
    from comps_engine import evaluate_single_comp
    from financial_data import fetch_single

    session = sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found. Run an analysis first.")

    intake_dict = session["intake"]
    existing_comps: list[dict] = session["result"].get("comps", [])

    # Resolve the query to a ticker + company name
    try:
        ticker, company_name = await _resolve_ticker(body.query)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    # Duplicate check
    existing_tickers = {c["ticker"].upper() for c in existing_comps}
    if ticker in existing_tickers:
        raise HTTPException(
            status_code=409,
            detail=f"{ticker} ({company_name}) is already in the comp set.",
        )

    # Fetch financial data and evaluate in parallel
    try:
        fd, comp_result = await asyncio.gather(
            fetch_single(ticker),
            evaluate_single_comp(ticker, company_name, intake_dict, existing_comps),
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.error(f"add_comp failed for {ticker}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

    # Use resolved company name from financial data if richer
    resolved_name = (fd.company_name if fd and fd.company_name else company_name)

    new_comp = {
        "ticker": ticker,
        "company_name": resolved_name,
        "similarity_score": comp_result.similarity_score,
        "similarity_rationale": comp_result.similarity_rationale,
        "similarity_flags": comp_result.similarity_flags,
        "caution_note": comp_result.caution_note,
        "primary_comp": comp_result.primary_comp,
        "source": "Manual",
        "sec_verified": False,
        "financial_data": {
            "ticker": fd.ticker if fd else ticker,
            "company_name": resolved_name,
            "market_cap_b": fd.market_cap_b if fd else None,
            "enterprise_value_b": fd.enterprise_value_b if fd else None,
            "ev_revenue_ltm": fd.ev_revenue_ltm if fd else None,
            "ev_ebitda_ltm": fd.ev_ebitda_ltm if fd else None,
            "revenue_growth_pct": fd.revenue_growth_pct if fd else None,
            "gross_margin_pct": fd.gross_margin_pct if fd else None,
            "ebitda_margin_pct": fd.ebitda_margin_pct if fd else None,
            "rule_of_40": fd.rule_of_40 if fd else None,
            "ev_revenue_ntm": fd.ev_revenue_ntm if fd else None,
            "ev_ebitda_ntm": fd.ev_ebitda_ntm if fd else None,
            "data_source": fd.data_source if fd else "unavailable",
            "ntm_available": fd.ntm_available if fd else False,
        } if fd else None,
    }

    # Persist into session for export consistency
    session["result"]["comps"].append(new_comp)

    return JSONResponse(content=new_comp)


@app.get("/api/export/{session_id}")
async def export_excel(session_id: str):
    from export import generate_excel

    session = sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found. Run an analysis first.")

    try:
        excel_bytes = generate_excel(session["result"], session["intake"])
        company_name = session["intake"].get("company_name", "CompsIQ").replace(" ", "_")
        filename = f"CompsIQ_{company_name}_{datetime.now().strftime('%Y%m%d')}.xlsx"
        return Response(
            content=excel_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as e:
        logger.error(f"Export failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Export failed: {e}")


# ---------------------------------------------------------------------------
# Static files — must be LAST (catch-all)
# ---------------------------------------------------------------------------

app.mount("/", StaticFiles(directory="static", html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
