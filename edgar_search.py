"""
edgar_search.py
SEC EDGAR competitor mention search using edgartools + EFTS free endpoint.
Identifies public companies that name the target private company as a competitor
in their 10-K filings.
"""

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

import aiohttp
import anthropic
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
SEC_HEADERS = {"User-Agent": "CompsIQ research tool contact@compsiq.com"}

# Set edgartools identity once at module load
try:
    from edgar import set_identity
    set_identity("CompsIQ research tool contact@compsiq.com")
    logger.info("edgartools identity set successfully")
except Exception as e:
    logger.warning(f"Could not set edgartools identity: {e}")


@dataclass
class EdgarResult:
    ticker: str
    company_name: str
    cik: str
    filing_date: str
    accession_no: str
    mention_count: int
    confirming_quote: str
    confidence: str          # "high" or "medium"
    competition_context: str
    sec_filing_url: str


# ---------------------------------------------------------------------------
# Step 1: EFTS Discovery
# ---------------------------------------------------------------------------

async def _efts_search(session: aiohttp.ClientSession, query: str, max_results: int = 20) -> list[dict]:
    """Query the SEC EFTS full-text search for 10-K filings mentioning the query."""
    start_date = (datetime.now() - timedelta(days=1095)).strftime("%Y-%m-%d")
    end_date = datetime.now().strftime("%Y-%m-%d")

    params = {
        "q": query,
        "forms": "10-K",
        "dateRange": "custom",
        "startdt": start_date,
        "enddt": end_date,
        "from": "0",
        "size": str(max_results),
    }

    try:
        async with session.get(
            EFTS_URL, params=params, headers=SEC_HEADERS, timeout=aiohttp.ClientTimeout(total=15)
        ) as resp:
            if resp.status != 200:
                logger.warning(f"EFTS returned status {resp.status} for query: {query}")
                return []
            data = await resp.json(content_type=None)
            hits = data.get("hits", {}).get("hits", [])
            return hits
    except asyncio.TimeoutError:
        logger.warning(f"EFTS timeout for query: {query}")
        return []
    except Exception as e:
        logger.warning(f"EFTS search failed for query '{query}': {e}")
        return []


def _normalize_accession(raw_id: str) -> str:
    """
    Convert raw EFTS _id to formatted XXXXXXXXXX-XX-XXXXXX accession number.
    EFTS _id format: '0001640147-25-000052:ex-211snowflake.htm'
    adsh field format: '0001640147-25-000052'
    """
    # Strip filename after colon (EFTS _id format)
    if ":" in raw_id:
        raw_id = raw_id.split(":")[0]
    # If already formatted (contains dashes in right places), return as-is
    if re.match(r"^\d{10}-\d{2}-\d{6}$", raw_id):
        return raw_id
    # Strip remaining dashes/slashes and reformat
    clean = raw_id.replace("-", "").replace("/", "").strip()
    if len(clean) == 18:
        return f"{clean[:10]}-{clean[10:12]}-{clean[12:]}"
    return raw_id


async def _discover_filings(company_name: str, aliases: list[str]) -> list[dict]:
    """
    Run multiple EFTS queries and return deduplicated filing hits.
    Caps at 15 unique filings.
    """
    search_queries = [
        f'"{company_name}"',
        f'"{company_name}" competitor',
        f'"{company_name}" competition',
    ]
    for alias in (aliases or []):
        search_queries.append(f'"{alias}"')

    seen_accessions: set[str] = set()
    all_hits: list[dict] = []

    async with aiohttp.ClientSession() as session:
        tasks = [_efts_search(session, q) for q in search_queries]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    for batch in results:
        if isinstance(batch, Exception):
            continue
        for hit in batch:
            src = hit.get("_source", {})
            # Prefer the clean 'adsh' field; fall back to parsing '_id'
            raw_id = src.get("adsh") or hit.get("_id", "")
            acc_no = _normalize_accession(raw_id)
            if not acc_no:
                continue
            # Enrich hit with parsed metadata for downstream use
            display_names = src.get("display_names", [])
            hit["_normalized_accession"] = acc_no
            hit["_entity_name"] = display_names[0] if display_names else ""
            hit["_file_date"] = src.get("file_date", "")
            if acc_no not in seen_accessions:
                seen_accessions.add(acc_no)
                all_hits.append(hit)
            if len(all_hits) >= 15:
                break
        if len(all_hits) >= 15:
            break

    logger.info(f"EFTS discovered {len(all_hits)} unique 10-K filings mentioning '{company_name}'")
    return all_hits[:15]


# ---------------------------------------------------------------------------
# Step 2: edgartools extraction
# ---------------------------------------------------------------------------

def _extract_competition_section(full_text: str, target_name: str) -> str:
    """
    Search the filing text for a competition section containing the target company.
    Returns up to 3,000 chars of context.
    """
    competition_headers = re.compile(
        r"(competition|competitive landscape|competitors|competitive environment|competitive market)",
        re.IGNORECASE,
    )

    # Find all competition section positions
    for match in competition_headers.finditer(full_text):
        start = match.start()
        # Check if target name appears within 3000 chars of this header
        snippet = full_text[start : start + 3000]
        if target_name.lower() in snippet.lower():
            return snippet[:3000]

    # Fallback: return 3000 chars around the first target mention
    idx = full_text.lower().find(target_name.lower())
    if idx >= 0:
        snippet_start = max(0, idx - 500)
        return full_text[snippet_start : snippet_start + 3000]

    return ""


async def _process_filing(accession_no: str, target_company_name: str) -> Optional[dict]:
    """
    Load a single filing via edgartools, search for target company, extract context.
    Returns raw dict for Claude validation, or None to skip.
    """
    try:
        from edgar import get_by_accession_number
    except ImportError:
        logger.error("edgartools not installed — edgar_search will return empty results")
        return None

    try:
        loop = asyncio.get_event_loop()
        filing = await loop.run_in_executor(None, get_by_accession_number, accession_no)
    except Exception as e:
        logger.debug(f"Failed to load filing {accession_no}: {e}")
        return None

    try:
        company_name_filer = getattr(filing, "company", "") or ""
        ticker = getattr(filing, "ticker", None)
        filing_date = str(getattr(filing, "filing_date", ""))
        cik = str(getattr(filing, "cik", ""))

        # Search within the filing
        try:
            mentions = filing.search(target_company_name)
            mention_count = len(mentions) if mentions else 0
        except Exception:
            mention_count = 0
            mentions = []

        if mention_count == 0:
            return None  # EFTS matched but edgartools couldn't confirm

        # Get competition section context
        try:
            loop = asyncio.get_event_loop()
            full_text = await loop.run_in_executor(None, lambda: filing.text())
            competition_context = _extract_competition_section(full_text, target_company_name)
        except Exception:
            competition_context = str(mentions[0]) if mentions else ""

        # Resolve ticker if missing
        if not ticker:
            try:
                from edgar import Company
                company_obj = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: Company(cik=int(cik))
                )
                tickers_list = getattr(company_obj, "tickers", [])
                ticker = tickers_list[0] if tickers_list else None
            except Exception:
                ticker = None

        if not ticker:
            logger.debug(f"Could not resolve ticker for {company_name_filer} (CIK: {cik})")
            return None

        return {
            "ticker": str(ticker).upper().strip(),
            "company_name": company_name_filer,
            "cik": cik,
            "filing_date": filing_date,
            "accession_no": accession_no,
            "mention_count": mention_count,
            "competition_context": competition_context[:3000],
        }

    except Exception as e:
        logger.debug(f"Error processing filing {accession_no}: {e}")
        return None


# ---------------------------------------------------------------------------
# Step 3: Claude validation
# ---------------------------------------------------------------------------

async def _validate_with_claude(filing_data: dict, target_company_name: str) -> Optional[EdgarResult]:
    """
    Use Claude to verify that the filing explicitly names the target as a competitor.
    Returns EdgarResult if confidence is high/medium, else None.
    """
    if not ANTHROPIC_API_KEY:
        logger.warning("ANTHROPIC_API_KEY not set — skipping Claude validation for SEC filings")
        return None

    client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)
    company_name_filer = filing_data["company_name"]
    context = filing_data["competition_context"]

    validation_prompt = f"""You are analyzing a passage from {company_name_filer}'s SEC 10-K filing.

Does this passage explicitly identify "{target_company_name}" as a named competitor of {company_name_filer}?

Answer with ONLY a JSON object — no markdown, no explanation:
{{
  "is_competitor": true,
  "confidence": "high",
  "confirming_quote": "the exact sentence that confirms this, or null if not a competitor"
}}

PASSAGE:
{context[:2000]}"""

    try:
        message = await client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=300,
            messages=[{"role": "user", "content": validation_prompt}],
        )
        raw = message.content[0].text.strip()
        if raw.startswith("```"):
            lines = raw.split("\n")
            raw = "\n".join(lines[1:-1])
        parsed = json.loads(raw)

        is_competitor = parsed.get("is_competitor", False)
        confidence = parsed.get("confidence", "low")
        confirming_quote = parsed.get("confirming_quote") or ""

        if not is_competitor or confidence not in ("high", "medium"):
            return None

        cik = filing_data["cik"]
        return EdgarResult(
            ticker=filing_data["ticker"],
            company_name=filing_data["company_name"],
            cik=cik,
            filing_date=filing_data["filing_date"],
            accession_no=filing_data["accession_no"],
            mention_count=filing_data["mention_count"],
            confirming_quote=confirming_quote,
            confidence=confidence,
            competition_context=filing_data["competition_context"][:500],
            sec_filing_url=f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=10-K",
        )

    except json.JSONDecodeError as e:
        logger.debug(f"Claude validation JSON parse error for {company_name_filer}: {e}")
        return None
    except Exception as e:
        logger.debug(f"Claude validation failed for {company_name_filer}: {e}")
        return None


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def find_competitor_mentions(
    company_name: str,
    aliases: list[str] = None,
) -> list[EdgarResult]:
    """
    Find public companies whose 10-K filings name the target company as a competitor.
    Returns validated EdgarResult objects (empty list on any failure).
    """
    aliases = aliases or []

    try:
        # Step 1: Discover filings via EFTS
        hits = await _discover_filings(company_name, aliases)
        if not hits:
            logger.info(f"No EFTS results for '{company_name}'")
            return []

        # Step 2: Process filings via edgartools (with rate limiting)
        filing_data_list: list[dict] = []
        for hit in hits:
            accession_no = hit.get("_normalized_accession") or hit.get("_id", "")
            if not accession_no:
                continue
            result = await _process_filing(accession_no, company_name)
            if result:
                filing_data_list.append(result)
            await asyncio.sleep(0.15)  # respect SEC rate limits

        logger.info(f"edgartools extracted data from {len(filing_data_list)} filings")

        if not filing_data_list:
            return []

        # Step 3: Validate with Claude
        validation_tasks = [
            _validate_with_claude(fd, company_name) for fd in filing_data_list
        ]
        validated = await asyncio.gather(*validation_tasks, return_exceptions=True)

        results: list[EdgarResult] = []
        for v in validated:
            if isinstance(v, Exception):
                logger.debug(f"Validation task raised: {v}")
                continue
            if v is not None:
                results.append(v)

        # Deduplicate by ticker (keep highest mention_count)
        seen_tickers: dict[str, EdgarResult] = {}
        for r in results:
            if r.ticker not in seen_tickers or r.mention_count > seen_tickers[r.ticker].mention_count:
                seen_tickers[r.ticker] = r

        final = list(seen_tickers.values())
        logger.info(f"SEC EDGAR search: {len(final)} validated competitor mentions for '{company_name}'")
        return final

    except Exception as e:
        logger.error(f"edgar_search failed for '{company_name}': {e}", exc_info=True)
        return []
