"""
comps_engine.py
Claude AI-powered comparable company identification for CompsIQ.
"""

import json
import logging
from dataclasses import dataclass, field
from typing import Optional
import anthropic
from dotenv import load_dotenv
import os

load_dotenv()
logger = logging.getLogger(__name__)

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")

SYSTEM_PROMPT = """You are a senior investment professional on a valuation team at a major asset manager.
Your job is to identify the most appropriate publicly traded comparable companies for
valuing a private company. You think like an analyst preparing a valuation memo — you
select comps based on genuine business model similarity, not just SIC codes or sector labels.
When selecting comps, you weight these factors (in order of importance):

1. Revenue model (recurring vs transactional, subscription vs usage-based)
2. Customer type and segment (enterprise, mid-market, SMB, consumer)
3. Go-to-market motion (direct sales, PLG, channel, marketplace)
4. End market exposure and industry vertical
5. Margin structure and capital intensity
6. Growth stage and scale
7. Geographic mix

You write comp rationales like analyst memo footnotes — precise, professional, and
specific about WHY this company is or isn't a clean comp."""


@dataclass
class CompResult:
    ticker: str
    company_name: str
    similarity_score: float
    similarity_rationale: str
    similarity_flags: list[str] = field(default_factory=list)
    caution_note: Optional[str] = None
    primary_comp: bool = False
    source: str = "AI"
    sec_verified: bool = False


@dataclass
class CompsEngineResult:
    comps: list[CompResult]
    comp_set_commentary: str


def _build_user_prompt(intake: dict) -> str:
    ebitda_val = intake.get("ebitda_ltm", 0)
    ebitda_desc = "positive" if ebitda_val and ebitda_val >= 0 else "negative (pre-profitability)"
    geography = ", ".join(intake.get("geography", [])) if intake.get("geography") else "Not specified"

    return f"""Identify 8-10 publicly traded comparable companies for the following private company.
Return ONLY valid JSON matching the schema below. No markdown, no explanation outside the JSON.

PRIVATE COMPANY PROFILE:
Name: {intake.get("company_name", "Unknown")}
Sector: {intake.get("sector", "Unknown")} > {intake.get("sub_vertical", "Unknown")}
Business Model: {intake.get("business_model", "Unknown")}
Geography: {geography}
LTM Revenue: ${intake.get("revenue_ltm", "N/A")}M
LTM EBITDA: ${ebitda_val}M ({ebitda_desc})
Revenue Growth: {intake.get("revenue_growth_pct", "N/A")}%
Gross Margin: {intake.get("gross_margin_pct", "N/A")}%
Growth Stage: {intake.get("growth_stage", "Unknown")}
Description: {intake.get("description", "Not provided")}

Return this exact JSON structure:
{{
  "comps": [
    {{
      "ticker": "CRM",
      "company_name": "Salesforce, Inc.",
      "similarity_score": 8.2,
      "similarity_rationale": "2-3 sentence analyst-style rationale. Must reference specific business model attributes that make this comparable. Written like a valuation memo footnote.",
      "similarity_flags": ["Enterprise SaaS", "Land-and-expand GTM", "High gross margin profile"],
      "caution_note": "Optional: one sentence flagging any reason this comp might be misleading (size premium, different margin profile, etc.). Omit key if not applicable.",
      "primary_comp": true
    }}
  ],
  "comp_set_commentary": "2-3 sentences describing the overall comp set selection rationale and any notable limitations."
}}

IMPORTANT:
- Include any publicly traded company that is a genuinely appropriate comp regardless of market cap — large-caps (Microsoft, Salesforce, etc.) are valid comps if they share meaningful business model similarity with the target
- If a large-cap is included, use the caution_note field to flag any size premium or scale difference that analysts should account for
- Include at least 2-3 comps that are most size-appropriate for the target alongside any large-cap comps
- primary_comp: true for your 5 highest-conviction comps, false for the others
- similarity_score: float from 1.0 to 10.0
- All tickers must be valid US-listed public company tickers"""


async def evaluate_single_comp(
    ticker: str,
    company_name: str,
    intake_data: dict,
    existing_comps: list[dict],
) -> CompResult:
    """
    Evaluate one manually-specified company as a potential comp in the context
    of the target company profile and the existing comp set.
    """
    if not ANTHROPIC_API_KEY:
        raise ValueError("ANTHROPIC_API_KEY is not set")

    client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)

    ebitda_val = intake_data.get("ebitda_ltm", 0)
    ebitda_desc = "positive" if ebitda_val and ebitda_val >= 0 else "negative (pre-profitability)"
    geography = ", ".join(intake_data.get("geography", [])) or "Not specified"

    existing_summary = "\n".join(
        f"  - {c.get('ticker')} ({c.get('company_name', '')})"
        for c in existing_comps[:12]
    ) or "  (none yet)"

    prompt = f"""You are a senior investment professional evaluating whether a specific publicly traded company is an appropriate comparable for valuing a private company.

TARGET COMPANY PROFILE:
Name: {intake_data.get("company_name", "Unknown")}
Sector: {intake_data.get("sector", "Unknown")} > {intake_data.get("sub_vertical", "Unknown")}
Business Model: {intake_data.get("business_model", "Unknown")}
Geography: {geography}
LTM Revenue: ${intake_data.get("revenue_ltm", "N/A")}M
LTM EBITDA: ${ebitda_val}M ({ebitda_desc})
Revenue Growth: {intake_data.get("revenue_growth_pct", "N/A")}%
Gross Margin: {intake_data.get("gross_margin_pct", "N/A")}%
Growth Stage: {intake_data.get("growth_stage", "Unknown")}
Description: {intake_data.get("description", "Not provided")}

EXISTING COMP SET (for context):
{existing_summary}

COMPANY TO EVALUATE:
Ticker: {ticker}
Company: {company_name}

Assess this company as a potential comparable in the context of the target profile and existing comp set.
Return ONLY valid JSON — no markdown, no text outside the JSON:
{{
  "similarity_score": 7.2,
  "similarity_rationale": "2-3 sentence analyst-style rationale. Reference specific business model attributes that support or limit comparability. Written like a valuation memo footnote.",
  "similarity_flags": ["Tag1", "Tag2"],
  "caution_note": "One sentence flagging any notable limitation (size, margin profile, geography, etc.). Omit key entirely if no meaningful caution.",
  "primary_comp": false
}}"""

    try:
        message = await client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=1024,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = message.content[0].text.strip()
        if raw.startswith("```"):
            lines = raw.split("\n")
            raw = "\n".join(lines[1:-1]) if lines[-1].strip() == "```" else "\n".join(lines[1:])

        parsed = json.loads(raw)
        return CompResult(
            ticker=ticker,
            company_name=company_name,
            similarity_score=float(parsed.get("similarity_score", 5.0)),
            similarity_rationale=parsed.get("similarity_rationale", ""),
            similarity_flags=parsed.get("similarity_flags", []),
            caution_note=parsed.get("caution_note") or None,
            primary_comp=bool(parsed.get("primary_comp", False)),
            source="Manual",
            sec_verified=False,
        )
    except json.JSONDecodeError as e:
        logger.error(f"evaluate_single_comp JSON parse error for {ticker}: {e}")
        raise ValueError(f"Claude returned invalid JSON: {e}")
    except Exception as e:
        logger.error(f"evaluate_single_comp failed for {ticker}: {e}")
        raise


async def identify_comps(intake_data: dict) -> CompsEngineResult:
    """
    Call Claude API to identify comparable public companies for the given private company.
    Returns a CompsEngineResult with comp list and commentary.
    """
    if not ANTHROPIC_API_KEY:
        raise ValueError("ANTHROPIC_API_KEY is not set")

    client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)
    user_prompt = _build_user_prompt(intake_data)

    logger.info(f"Calling Claude to identify comps for: {intake_data.get('company_name')}")

    try:
        message = await client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=4096,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
        )

        raw_text = message.content[0].text.strip()

        # Strip markdown code fences if present
        if raw_text.startswith("```"):
            lines = raw_text.split("\n")
            raw_text = "\n".join(lines[1:-1]) if lines[-1].strip() == "```" else "\n".join(lines[1:])

        parsed = json.loads(raw_text)

        comps = []
        for c in parsed.get("comps", []):
            ticker = str(c.get("ticker", "")).upper().strip()
            if not ticker:
                continue
            comps.append(
                CompResult(
                    ticker=ticker,
                    company_name=c.get("company_name", ticker),
                    similarity_score=float(c.get("similarity_score", 5.0)),
                    similarity_rationale=c.get("similarity_rationale", ""),
                    similarity_flags=c.get("similarity_flags", []),
                    caution_note=c.get("caution_note") or None,
                    primary_comp=bool(c.get("primary_comp", False)),
                    source="AI",
                    sec_verified=False,
                )
            )

        commentary = parsed.get("comp_set_commentary", "")
        logger.info(f"Claude identified {len(comps)} comps")
        return CompsEngineResult(comps=comps, comp_set_commentary=commentary)

    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse Claude JSON response: {e}\nRaw: {raw_text[:500]}")
        raise ValueError(f"Claude returned invalid JSON: {e}")
    except Exception as e:
        logger.error(f"Claude API error: {e}")
        raise
