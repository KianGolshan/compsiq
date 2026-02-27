"""
export.py
Excel export for CompsIQ — generates a 4-sheet professional workbook.
"""

import io
from typing import Any, Optional, Union
from dataclasses import dataclass

import openpyxl
from openpyxl.styles import (
    Font, PatternFill, Alignment, Border, Side, numbers
)
from openpyxl.utils import get_column_letter


# ---------------------------------------------------------------------------
# Style constants
# ---------------------------------------------------------------------------

NAVY = "0A1628"
LIGHT_BLUE_ROW = "F0F4FF"
ALT_ROW = "F7F9FF"
WHITE = "FFFFFF"
DARK_ROW = "0D1A2D"
GREEN_FILL = "E6F9EE"
AMBER_FILL = "FFF8E1"
ORANGE_FILL = "FFF3E0"

def _navy_fill() -> PatternFill:
    return PatternFill("solid", fgColor=NAVY)

def _light_fill() -> PatternFill:
    return PatternFill("solid", fgColor=LIGHT_BLUE_ROW)

def _alt_fill() -> PatternFill:
    return PatternFill("solid", fgColor=ALT_ROW)

def _dark_fill() -> PatternFill:
    return PatternFill("solid", fgColor=DARK_ROW)

def _white_fill() -> PatternFill:
    return PatternFill("solid", fgColor=WHITE)

def _score_fill(score: Optional[float]) -> Optional[PatternFill]:
    if score is None:
        return None
    if score >= 8.0:
        return PatternFill("solid", fgColor="E6F9EE")
    if score >= 6.0:
        return PatternFill("solid", fgColor="FFF8E1")
    return PatternFill("solid", fgColor="FFF3E0")

def _bold_white(size: int = 11) -> Font:
    return Font(bold=True, color=WHITE, size=size, name="Calibri")

def _bold(size: int = 11, color: str = "000000") -> Font:
    return Font(bold=True, size=size, name="Calibri", color=color)

def _normal(size: int = 10, color: str = "000000") -> Font:
    return Font(size=size, name="Calibri", color=color)

def _thin_border() -> Border:
    thin = Side(style="thin", color="D0D9F0")
    return Border(left=thin, right=thin, top=thin, bottom=thin)

def _center() -> Alignment:
    return Alignment(horizontal="center", vertical="center")

def _right() -> Alignment:
    return Alignment(horizontal="right", vertical="center")

def _left(wrap: bool = False) -> Alignment:
    return Alignment(horizontal="left", vertical="center", wrap_text=wrap)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fmt_multiple(val: Optional[Union[float, str]]) -> str:
    if val is None:
        return "N/A"
    if val == "NM":
        return "NM"
    try:
        return f"{float(val):.1f}x"
    except (TypeError, ValueError):
        return "N/A"


def _fmt_pct(val: Optional[float]) -> str:
    if val is None:
        return "N/A"
    try:
        return f"{float(val):.1f}%"
    except (TypeError, ValueError):
        return "N/A"


def _fmt_b(val: Optional[float]) -> str:
    if val is None:
        return "N/A"
    try:
        return f"${float(val):.2f}B"
    except (TypeError, ValueError):
        return "N/A"


def _fmt_ev_m(val: Optional[float]) -> str:
    if val is None:
        return "N/A"
    try:
        v = float(val)
        if v >= 1000:
            return f"${v/1000:.1f}B"
        return f"${v:.0f}M"
    except (TypeError, ValueError):
        return "N/A"


def _auto_fit(ws, min_width: int = 10, max_width: int = 50):
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            try:
                if cell.value:
                    max_len = max(max_len, len(str(cell.value)))
            except Exception:
                pass
        ws.column_dimensions[col_letter].width = min(max(max_len + 2, min_width), max_width)


def _write_header_row(ws, headers: list[str], row: int = 1):
    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=row, column=col_idx, value=header)
        cell.font = _bold_white()
        cell.fill = _navy_fill()
        cell.alignment = _center()
        cell.border = _thin_border()


def _median(values: list) -> Optional[float]:
    clean = sorted([v for v in values if v is not None and v != "NM"])
    if not clean:
        return None
    n = len(clean)
    mid = n // 2
    return (clean[mid - 1] + clean[mid]) / 2 if n % 2 == 0 else clean[mid]


def _mean(values: list) -> Optional[float]:
    clean = [v for v in values if v is not None and v != "NM"]
    return sum(clean) / len(clean) if clean else None


def _percentile(values: list, pct: float) -> Optional[float]:
    clean = sorted([v for v in values if v is not None and v != "NM"])
    if not clean:
        return None
    idx = (len(clean) - 1) * pct / 100
    lo, hi = int(idx), min(int(idx) + 1, len(clean) - 1)
    return clean[lo] + (clean[hi] - clean[lo]) * (idx - lo)


# ---------------------------------------------------------------------------
# Sheet 1: Comps Sheet
# ---------------------------------------------------------------------------

def _build_comps_sheet(ws, comps: list[dict]):
    ws.title = "Comps Sheet"
    ws.freeze_panes = "A2"

    headers = [
        "Ticker", "Company", "Similarity Score",
        "Mkt Cap ($B)", "EV ($B)",
        "EV/Rev LTM", "EV/EBITDA LTM",
        "Rev Growth %", "Gross Margin %", "EBITDA Margin %",
        "Rule of 40", "EV/Rev NTM", "EV/EBITDA NTM",
        "Source", "SEC Verified",
    ]
    _write_header_row(ws, headers)

    numeric_cols: dict[str, list] = {h: [] for h in headers}

    for row_idx, comp in enumerate(comps, 2):
        fd = comp.get("financial_data") or {}
        score = comp.get("similarity_score")
        fill = _light_fill() if row_idx % 2 == 0 else _white_fill()
        gold_row = comp.get("sec_verified", False)

        values = [
            comp.get("ticker", ""),
            comp.get("company_name", ""),
            score,
            fd.get("market_cap_b"),
            fd.get("enterprise_value_b"),
            fd.get("ev_revenue_ltm"),
            fd.get("ev_ebitda_ltm"),
            fd.get("revenue_growth_pct"),
            fd.get("gross_margin_pct"),
            fd.get("ebitda_margin_pct"),
            fd.get("rule_of_40"),
            fd.get("ev_revenue_ntm"),
            fd.get("ev_ebitda_ntm"),
            comp.get("source", "AI"),
            "✓" if gold_row else "",
        ]

        for col_idx, val in enumerate(values, 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            header = headers[col_idx - 1]

            if val is None:
                cell.value = "N/A"
            elif val == "NM":
                cell.value = "NM"
            else:
                cell.value = val

            cell.fill = _score_fill(score) if col_idx == 3 else fill
            if gold_row and col_idx not in (3,):
                cell.fill = PatternFill("solid", fgColor="FFFBEA")
            cell.border = _thin_border()
            cell.alignment = _right() if col_idx > 3 else _left()
            cell.font = _normal()

            # Collect numeric values for stats
            if isinstance(val, (int, float)) and header in numeric_cols:
                numeric_cols[header].append(val)

    # Summary stats row
    stat_row = len(comps) + 2
    ws.cell(row=stat_row, column=1, value="Comp Set Stats").font = _bold(color="FFFFFF")
    ws.cell(row=stat_row, column=1).fill = _dark_fill()

    stat_labels = ["Median", "Mean", "25th Pct", "75th Pct"]
    for i, label in enumerate(stat_labels):
        r = stat_row + i
        ws.cell(row=r, column=1, value=label).font = _bold()
        ws.cell(row=r, column=1).fill = PatternFill("solid", fgColor="EEF2FF")

        for col_idx, header in enumerate(headers[2:], 3):  # numeric cols start at 3
            vals = numeric_cols.get(header, [])
            v = None
            if label == "Median":
                v = _median(vals)
            elif label == "Mean":
                v = _mean(vals)
            elif label == "25th Pct":
                v = _percentile(vals, 25)
            elif label == "75th Pct":
                v = _percentile(vals, 75)
            cell = ws.cell(row=r, column=col_idx)
            cell.value = round(v, 2) if v is not None else "N/A"
            cell.font = _bold()
            cell.fill = PatternFill("solid", fgColor="EEF2FF")
            cell.alignment = _right()
            cell.border = _thin_border()

    _auto_fit(ws)


# ---------------------------------------------------------------------------
# Sheet 2: Implied Valuation
# ---------------------------------------------------------------------------

def _build_valuation_sheet(ws, intake: dict, implied: dict):
    ws.title = "Implied Valuation"
    ws.column_dimensions["A"].width = 35
    ws.column_dimensions["B"].width = 20

    def write_section(title: str, row: int):
        cell = ws.cell(row=row, column=1, value=title)
        cell.font = _bold_white(12)
        cell.fill = _navy_fill()
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=2)

    def write_kv(label: str, val: Any, row: int, bold_val: bool = False):
        lc = ws.cell(row=row, column=1, value=label)
        vc = ws.cell(row=row, column=2, value=val)
        lc.font = _normal()
        vc.font = _bold() if bold_val else _normal()
        vc.alignment = _right()
        lc.fill = _white_fill()
        vc.fill = _white_fill()
        lc.border = _thin_border()
        vc.border = _thin_border()

    r = 1
    write_section("Target Company", r); r += 1
    write_kv("Company Name", intake.get("company_name", ""), r); r += 1
    write_kv("LTM Revenue ($M)", intake.get("revenue_ltm"), r); r += 1
    write_kv("LTM EBITDA ($M)", intake.get("ebitda_ltm"), r); r += 1
    write_kv("Revenue Growth (%)", intake.get("revenue_growth_pct"), r); r += 1
    write_kv("Gross Margin (%)", intake.get("gross_margin_pct"), r); r += 2

    write_section("LTM Multiples — Comp Set", r); r += 1
    write_kv("Median EV/Revenue (LTM)", _fmt_multiple(implied.get("median_ev_revenue_ltm")), r); r += 1
    write_kv("Mean EV/Revenue (LTM)", _fmt_multiple(implied.get("mean_ev_revenue_ltm")), r); r += 1
    write_kv("25th Pct EV/Revenue", _fmt_multiple(implied.get("p25_ev_revenue")), r); r += 1
    write_kv("75th Pct EV/Revenue", _fmt_multiple(implied.get("p75_ev_revenue")), r); r += 1
    write_kv("Median EV/EBITDA (LTM)", _fmt_multiple(implied.get("median_ev_ebitda_ltm")), r); r += 2

    write_section("Implied Enterprise Value (EV/Revenue)", r); r += 1
    write_kv("Low (25th Pct)", _fmt_ev_m(implied.get("ev_range_low_m")), r, bold_val=True); r += 1
    write_kv("High (75th Pct)", _fmt_ev_m(implied.get("ev_range_high_m")), r, bold_val=True); r += 2

    write_section("Outlier Sensitivity", r); r += 1
    outlier_ticker = implied.get("outlier_ticker")
    outlier_mult = implied.get("outlier_multiple")
    median_ex = implied.get("median_ex_outlier")
    median_base = implied.get("median_ev_revenue_ltm")
    if outlier_ticker:
        note = (
            f"Excluding {outlier_ticker} (outlier high at {_fmt_multiple(outlier_mult)}) "
            f"shifts median EV/Revenue from {_fmt_multiple(median_base)} to {_fmt_multiple(median_ex)}"
        )
        write_kv("Outlier Note", note, r); r += 1
    else:
        write_kv("Outlier Note", "No significant outliers identified", r); r += 1

    if implied.get("ntm_ev_range_low_m") is not None:
        r += 1
        write_section("NTM Implied EV Range", r); r += 1
        write_kv("Low (25th Pct NTM)", _fmt_ev_m(implied.get("ntm_ev_range_low_m")), r, bold_val=True); r += 1
        write_kv("High (75th Pct NTM)", _fmt_ev_m(implied.get("ntm_ev_range_high_m")), r, bold_val=True); r += 1

    _auto_fit(ws, min_width=20, max_width=60)


# ---------------------------------------------------------------------------
# Sheet 3: Comp Rationales
# ---------------------------------------------------------------------------

def _build_rationales_sheet(ws, comps: list[dict]):
    ws.title = "Comp Rationales"
    ws.freeze_panes = "A2"

    headers = ["Ticker", "Company", "Score", "Primary", "Rationale", "Flags", "Caution Note", "Source"]
    _write_header_row(ws, headers)

    for row_idx, comp in enumerate(comps, 2):
        score = comp.get("similarity_score")
        is_primary = comp.get("primary_comp", False)

        # Score fill
        if score is not None and score >= 8.0:
            score_fill = PatternFill("solid", fgColor="C6EFCE")
            score_font = Font(bold=True, color="276221", name="Calibri")
        elif score is not None and score >= 6.0:
            score_fill = PatternFill("solid", fgColor="FFEB9C")
            score_font = Font(bold=True, color="9C6500", name="Calibri")
        else:
            score_fill = PatternFill("solid", fgColor="FFC7CE")
            score_font = Font(bold=True, color="9C0006", name="Calibri")

        row_fill = _light_fill() if row_idx % 2 == 0 else _white_fill()
        flags_str = " | ".join(comp.get("similarity_flags", []))

        values = [
            comp.get("ticker", ""),
            comp.get("company_name", ""),
            score,
            "✓ Primary" if is_primary else "",
            comp.get("similarity_rationale", ""),
            flags_str,
            comp.get("caution_note") or "",
            comp.get("source", "AI"),
        ]

        for col_idx, val in enumerate(values, 1):
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.border = _thin_border()
            cell.alignment = _left(wrap=True) if col_idx in (5, 6, 7) else _left()

            if col_idx == 3:
                cell.fill = score_fill
                cell.font = score_font
                cell.alignment = _center()
            else:
                cell.fill = row_fill
                cell.font = _normal()

        ws.row_dimensions[row_idx].height = 60

    # Column widths
    ws.column_dimensions["A"].width = 10
    ws.column_dimensions["B"].width = 25
    ws.column_dimensions["C"].width = 10
    ws.column_dimensions["D"].width = 12
    ws.column_dimensions["E"].width = 55
    ws.column_dimensions["F"].width = 40
    ws.column_dimensions["G"].width = 40
    ws.column_dimensions["H"].width = 12


# ---------------------------------------------------------------------------
# Sheet 4: SEC Filing Evidence
# ---------------------------------------------------------------------------

def _build_edgar_sheet(ws, edgar_results: list[dict], target_company: str, comp_tickers: set[str]):
    ws.title = "SEC Filing Evidence"

    # Title note
    ws.cell(row=1, column=1, value=f"Companies whose 10-K filings name '{target_company}' as a direct competitor").font = _bold(12)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=8)

    headers = [
        "Filing Company", "Ticker", "Filing Date", "Mentions",
        "Confidence", "Confirming Quote", "Competition Context", "EDGAR Link",
    ]
    _write_header_row(ws, headers, row=2)

    if not edgar_results:
        ws.cell(row=3, column=1, value=f"No 10-K filings found naming '{target_company}' as a competitor. Comps are based on AI analysis only.")
        ws.merge_cells(start_row=3, start_column=1, end_row=3, end_column=8)
        _auto_fit(ws)
        return

    for row_idx, er in enumerate(edgar_results, 3):
        ticker = er.get("ticker", "")
        in_comp_set = ticker.upper() in comp_tickers
        conf = er.get("confidence", "medium")
        conf_fill = PatternFill("solid", fgColor="C6EFCE") if conf == "high" else PatternFill("solid", fgColor="FFEB9C")
        row_fill = _light_fill() if row_idx % 2 == 0 else _white_fill()

        values = [
            er.get("company_name", ""),
            ticker + (" ✓" if in_comp_set else ""),
            er.get("filing_date", ""),
            er.get("mention_count", 0),
            conf.title(),
            er.get("confirming_quote", ""),
            er.get("competition_context", "")[:300],
            er.get("sec_filing_url", ""),
        ]

        for col_idx, val in enumerate(values, 1):
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.border = _thin_border()
            cell.alignment = _left(wrap=True) if col_idx in (6, 7) else _left()
            cell.font = _normal()

            if col_idx == 5:
                cell.fill = conf_fill
            else:
                cell.fill = row_fill

        ws.row_dimensions[row_idx].height = 50

    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 12
    ws.column_dimensions["C"].width = 14
    ws.column_dimensions["D"].width = 10
    ws.column_dimensions["E"].width = 14
    ws.column_dimensions["F"].width = 55
    ws.column_dimensions["G"].width = 45
    ws.column_dimensions["H"].width = 45


# ---------------------------------------------------------------------------
# Main export function
# ---------------------------------------------------------------------------

def generate_excel(analysis_result: dict, intake_data: dict) -> bytes:
    """
    Generate a 4-sheet Excel workbook and return it as bytes.
    """
    wb = openpyxl.Workbook()
    # Remove default sheet
    default_sheet = wb.active
    wb.remove(default_sheet)

    comps = analysis_result.get("comps", [])
    edgar_results = analysis_result.get("edgar_results", [])
    implied = analysis_result.get("implied_valuation") or {}
    target_name = intake_data.get("company_name", "Target")
    comp_tickers = {c.get("ticker", "").upper() for c in comps}

    ws1 = wb.create_sheet("Comps Sheet")
    _build_comps_sheet(ws1, comps)

    ws2 = wb.create_sheet("Implied Valuation")
    _build_valuation_sheet(ws2, intake_data, implied)

    ws3 = wb.create_sheet("Comp Rationales")
    _build_rationales_sheet(ws3, comps)

    ws4 = wb.create_sheet("SEC Filing Evidence")
    _build_edgar_sheet(ws4, edgar_results, target_name, comp_tickers)

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer.getvalue()
