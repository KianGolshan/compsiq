# CompsIQ

**AI-powered public comparable company finder for private company valuation analysis.**

CompsIQ is a full-stack web application built for investment professionals. Given a private company profile, it runs three parallel processes — Claude AI business model reasoning, SEC EDGAR 10-K filing search, and live financial data fetching — then synthesizes the results into a Bloomberg-style comps sheet with an implied valuation range.

---

## Features

- **Claude AI comp identification** — Selects publicly traded comps based on business model similarity (revenue model, GTM motion, customer segment, margin structure), not just SIC codes. Returns analyst-memo-style rationales for each comp.
- **SEC EDGAR filing intelligence** — Searches the last 3 years of 10-K filings via the SEC's free full-text search endpoint. Identifies public companies that have explicitly named the target as a direct competitor. Claude validates each match for accuracy.
- **Multi-source financial data** — Fetches LTM and NTM financials with a graceful fallback chain: Financial Modeling Prep → Finnhub → yfinance. No single source failure breaks the analysis.
- **Implied valuation range** — Calculates EV ranges using 25th–75th percentile multiples from the comp set, with outlier sensitivity analysis.
- **Excel export** — 4-sheet workbook: Comps Sheet, Implied Valuation, Comp Rationales, SEC Filing Evidence.
- **Bloomberg-terminal UI** — Single-file dark-theme frontend. No build tools, no npm.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11+ · FastAPI · asyncio |
| Frontend | Single HTML file (IBM Plex fonts, vanilla JS) |
| AI | Anthropic Claude claude-sonnet-4-6 |
| Financial data (primary) | Financial Modeling Prep (FMP) |
| Financial data (NTM estimates) | Finnhub |
| Financial data (fallback) | yfinance |
| SEC filing search | edgartools · SEC EFTS free endpoint |
| Excel export | openpyxl |

---

## Project Structure

```
compsiq/
├── main.py              # FastAPI app — all routes, async orchestration, implied valuation
├── comps_engine.py      # Claude API call — comp identification and rationale generation
├── financial_data.py    # FMP / Finnhub / yfinance data fetching with fallback logic
├── edgar_search.py      # SEC EDGAR competitor mention search (edgartools + EFTS)
├── export.py            # Excel workbook generation (4 sheets)
├── static/
│   └── index.html       # Complete single-file frontend (all CSS/JS inline)
├── requirements.txt
├── .env.example
└── .env                 # Your API keys (not committed)
```

---

## Setup

### 1. Clone / navigate to the project

```bash
cd /Users/kiangolshan/Dev/compsiq
```

### 2. Create and activate a virtual environment

```bash
python3 -m venv venv
source venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure API keys

The `.env` file is already created. Open it and fill in your keys:

```bash
open -e .env
```

```env
ANTHROPIC_API_KEY=sk-ant-...
FMP_API_KEY=...
FINNHUB_API_KEY=...
```

**Where to get each key:**

| Key | URL | Free tier? |
|---|---|---|
| `ANTHROPIC_API_KEY` | https://console.anthropic.com/settings/keys | Pay-per-use |
| `FMP_API_KEY` | https://financialmodelingprep.com/developer/docs | Yes (250 req/day) |
| `FINNHUB_API_KEY` | https://finnhub.io/register | Yes (60 req/min) |

> **Note:** Only `ANTHROPIC_API_KEY` is strictly required. If FMP or Finnhub keys are missing, the app falls back to yfinance automatically.

### 5. Run the server

```bash
uvicorn main:app --reload --port 8000
```

Open [http://localhost:8000](http://localhost:8000) in your browser.

---

## How It Works

### Analysis pipeline (on form submission)

```
User submits intake form
        │
        ├──► [Task 1] Claude AI identifies 8–10 comparable public companies
        │           Returns: tickers, similarity scores, analyst rationales
        │
        ├──► [Task 2] SEC EDGAR search runs concurrently
        │           EFTS full-text search → edgartools extraction → Claude validation
        │           Returns: public companies whose 10-Ks name the target as a competitor
        │
        └──► [Task 3] Financial data fetch (starts after Task 1 returns tickers)
                    FMP (LTM metrics) → Finnhub (NTM estimates) → yfinance (fallback)
                    Returns: EV, multiples, margins, growth for each comp

Results merged:
  - Comps appearing in both AI + SEC results → "SEC + AI" badge (gold row highlight)
  - SEC-only comps not in AI list → added as bonus comps
  - Implied EV range calculated from 25th–75th percentile multiples
  - Outlier sensitivity: impact of removing highest/lowest comp
```

### Data sources

**Financial Modeling Prep (primary)**
- LTM EV/Revenue, EV/EBITDA, gross margin, EBITDA margin, revenue growth
- Enterprise value, market cap, company profile

**Finnhub (NTM estimates)**
- Forward revenue and EBITDA estimates (next unreported fiscal year)
- Used to populate NTM multiple columns in Deep Dive view

**yfinance (fallback)**
- Activated automatically if FMP returns no data for a ticker
- Covers market cap, enterprise value, key ratios

**SEC EDGAR (no API key required)**
- EFTS endpoint: `https://efts.sec.gov/LATEST/search-index` — full-text search across all 10-K filings
- edgartools: parses filing text, extracts competition sections, resolves CIK → ticker
- Claude validates each match to confirm explicit competitor naming (filters out coincidental mentions)

---

## UI Reference

### Left panel — Intake form

| Field | Type | Notes |
|---|---|---|
| Company Name | Text | Used as the SEC EDGAR search term |
| Sector | Dropdown | 10 options |
| Sub-vertical | Text | Free text (e.g. "B2B SaaS", "Medical Devices") |
| Business Model | Radio | SaaS / Marketplace / Services / Hardware / Consumer / Industrial / Financial Services / Other |
| Geography | Multi-checkbox | North America / Europe / Asia-Pacific / Latin America / Global |
| Revenue (LTM) | Number | Required for implied valuation |
| EBITDA (LTM) | Number | Negative values show "NM" in multiples |
| Revenue Growth | Number | YoY % |
| Gross Margin | Number | % |
| Growth Stage | Radio | Early Stage / Growth / Mature / Declining |
| Description | Textarea | 3–5 sentences on business model and differentiators |

### Right panel — Results

**High Level view** (default): EV/Revenue LTM · EV/EBITDA LTM · Revenue Growth · Implied EV

**Deep Dive view** (toggle): Adds EV/Revenue NTM · EV/EBITDA NTM · Gross Margin · EBITDA Margin · Rule of 40

**Row badges:**
- `🤖 AI` — identified by Claude
- `🏛 SEC + AI` — identified by Claude AND confirmed by SEC 10-K filing (gold row)
- `🏛 SEC Only` — found only via SEC filing search

Click any row to expand the full analyst rationale, similarity flags, and caution notes.

---

## Excel Export

The exported workbook has four sheets:

| Sheet | Contents |
|---|---|
| **Comps Sheet** | Full comps table with all metrics, summary stats (median/mean/25th/75th pct) |
| **Implied Valuation** | Target financials, comp set multiples, EV ranges, outlier sensitivity |
| **Comp Rationales** | Full Claude-generated rationales, similarity flags, caution notes |
| **SEC Filing Evidence** | EDGAR results with confirming quotes and links to filings |

---

## Test Case

Use this input to validate the full pipeline end-to-end:

| Field | Value |
|---|---|
| Company Name | Meridian Analytics |
| Sector | Technology |
| Sub-vertical | B2B SaaS |
| Business Model | SaaS |
| Geography | North America |
| Revenue (LTM) | $85M |
| EBITDA (LTM) | -$12M |
| Revenue Growth | 35% |
| Gross Margin | 72% |
| Growth Stage | Growth |
| Description | Meridian Analytics is a B2B SaaS platform providing workflow automation and analytics tools to mid-market professional services firms. Sells to operations and finance teams at companies with 100-500 employees via a product-led growth motion with enterprise upsell. Per-seat subscription model with net revenue retention of approximately 115%. |

**Expected behavior:**
- Claude returns comps in the monday.com / Asana / HubSpot / Amplitude category
- EDGAR search returns 0 results (fictional company) — graceful empty state
- To test a real SEC search, use "Snowflake" or "Palantir" as the company name

---

## API Reference

### `POST /api/analyze`

Runs the full analysis pipeline.

**Request body:** intake form fields as JSON (see `IntakeForm` in `main.py`)

**Response:** full analysis result including comps, financial data, SEC results, implied valuation

### `GET /api/export/{session_id}`

Downloads the Excel workbook for a completed session.

### `GET /api/status/{session_id}`

Returns the current processing status for live UI updates.

### `GET /api/health`

Health check. Returns `{"status": "ok"}`.

---

## Error Handling

| Scenario | Behavior |
|---|---|
| FMP rate limit or outage | Automatically falls back to yfinance |
| Finnhub unavailable | NTM columns show "N/A"; LTM data unaffected |
| All sources fail for a ticker | Ticker included in table with all "N/A" values |
| Negative EBITDA | EV/EBITDA shows "NM" (not meaningful); never divides by negative |
| EDGAR search timeout | Returns empty SEC results silently; AI comps unaffected |
| edgartools filing load failure | Logs error, skips filing, continues with remaining |
| Claude API error | Returns HTTP 500 with clear message; shown as error state in UI |
| Session not found on export | Returns HTTP 404 |

---

## Environment Variables

```env
ANTHROPIC_API_KEY=      # Required — Claude AI
FMP_API_KEY=            # Recommended — primary financial data
FINNHUB_API_KEY=        # Recommended — NTM forward estimates
```

No key required for: yfinance · SEC EDGAR EFTS · edgartools

---

## Dependencies

```
fastapi              # Web framework
uvicorn[standard]    # ASGI server
anthropic            # Claude API client
python-dotenv        # .env file loading
requests             # HTTP (sync fallbacks)
httpx                # HTTP (async — FMP, Finnhub)
aiohttp              # HTTP (async — SEC EFTS)
yfinance             # Financial data fallback
finnhub-python       # Finnhub API client
edgartools>=5.0.0    # SEC filing parser
openpyxl             # Excel export
pandas               # Data manipulation
numpy                # Statistics (percentiles, median)
```
