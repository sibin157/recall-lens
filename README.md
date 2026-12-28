# RecallLens

**OpenVerse '26 Hackathon · Constraint-Solving Food Recall Decision Support**

Which missing factory record should a food safety officer retrieve first—and how can QA teams avoid over-recalling safe stock without ever risking a false negative?

RecallLens models incomplete factory floor records (shift registers, batch mixer sheets, dispatch gate passes, CIP cleaning logs, and rework sheets) in **Google OR-Tools CP-SAT**, prioritizes missing documents by **guaranteed packets narrowed per minute of retrieval effort**, supports **local RapidOCR / ONNX** receipt-signed scanning plus **Gemini Vision** messy paperwork capture, diagnoses contradictory paperwork via **Minimal Unsatisfiable Core (MUS)** proofs, schedules **1–3 parallel QA investigators**, and publishes a live **QR-linked shopkeeper verification portal** (`/check`).

## Quick Start (Local)

With Python 3.10+ (3.12 recommended):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe server.py
```

Open **http://127.0.0.1:5000/**.

- SQLite storage lives in `instance/recall.sqlite3`. For account-scoped persistence and auth, configure Supabase using [docs/supabase.md](docs/supabase.md).
- Shopkeeper public lookup UI runs at **http://127.0.0.1:5000/check**.

## Production Deployment

A `Procfile` is included for Render / Railway / Heroku-style platforms:

```sh
gunicorn server:app --bind 0.0.0.0:$PORT --workers 2 --threads 4
```

### Environment Variables (`.env`)

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `HOST` | No | `127.0.0.1` | Bind host for `python server.py` |
| `PORT` | No | `5000` | Bind port for `python server.py` |
| `RECALL_SIGNING_KEY` | No | *(ephemeral)* | Signing key for RapidOCR scan receipt verification |
| `GEMINI_API_KEY` | No | *(empty)* | Enables Gemini Vision extraction on handwritten/photo paperwork; falls back to RapidOCR + regex/PDF parsing when unset |
| `GEMINI_MODEL` | No | `gemini-2.5-flash` | Gemini model used for Vision paperwork capture |
| `SUPABASE_URL` / `SUPABASE_PUBLISHABLE_KEY` / `SUPABASE_DB_URL` | No | *(empty)* | Optional Supabase Auth + PostgreSQL persistence |

## Interactive map

**Geography** shows possible links from production runs to city destinations. The run markers are schematic. Dotted paths indicate possible exposure and solid paths indicate confirmed exposure. Select a city to inspect the evidence. **Production** shows the lot, runs and dispatches, including cases with unknown or repeated destinations. The map uses [Natural Earth land](https://www.naturalearthdata.com/downloads/50m-physical-vectors/50m-land/) and [populated places](https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-populated-places/). The locally bundled Manrope and IBM Plex Mono fonts include their OFL licenses in `assets/`.

The [default case](examples/ambiguous-dispatch.json) starts with 10,000 packets and eight feasible histories. It tracks one kilogram of spice lot S17. The two morning shipments could have come from either morning run. The afternoon shipments have the same ambiguity.

## Key Capabilities & Pre-Loaded Scenarios

1. **OR-Tools CP-SAT + Zero-False-Negative Certification**: Separates `direct_used[r]` (where mass balance applies) from transitive `contaminated[r]` (direct OR CIP residue carryover OR rework loops), and independently certifies exclusions via `verify_shipment_reachability_cpsat`.
2. **Time-Weighted Minimax & Parallel QA Scheduling**: Ranks records by `(CurrentScope - W(R)) / RetrievalTime(R)` (`pkts/min`), and schedules **1–3 QA staff** in parallel using exact outcome signature grouping (`pkts / wall_clock_min`).
3. **RapidOCR + Vision-AI Paperwork Capture**: Scans local photos (`POST /api/cases/{id}/scan`) with RapidOCR + SHA-256 signed receipts, and extracts messy PDF/photo sheets (`POST /api/paperwork/extract`) with confidence scores behind a 1-click human verification gate.
4. **MUS Conflict Diagnosis (`POST /api/diagnose`)**: Uses OR-Tools CP-SAT assumptions + deletion-based shrinking to pinpoint the minimal set of contradicting records or physical rules.
5. **Targeted Recall Notice, ₹ Financial Impact & Live `/check` Portal**: Generates FSSAI Reg. 6 / Schedule I alerts with offline inline SVG QR codes (`segno`), live `QUARANTINE_NOW` / `HOLD_VERIFY` / `CLEARED_SAFE` shopkeeper verdicts, and `₹` stock spared counters.
6. **Pre-Loaded Factory Scenarios**:
   - **AI Scan · S17** (`examples/ambiguous-dispatch.json` + local RapidOCR sample JPGs)
   - **1 · Spice Mix · Lot S17** (PRD baseline: Mixer vs. Shift)
   - **2 · Mustard Oil · Lot M42** (5-min ERP Shift Export vs. 45-min Cold-Storage Binder)
   - **3 · Milk Powder · Lot P09** (Mass-balance + capacity-coupled ambiguous dispatches)
   - **4 · Peanut Masala Bar · Lot B88** (Flagship CIP carryover, rework loop, parallel QA scheduling, ₹16.8L stock valuation)

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

See [docs/backend.md](docs/backend.md) for full API endpoints and payload contracts, and [docs/research.md](docs/research.md) for FSSAI regulatory alignment.
