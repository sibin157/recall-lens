# RecallLens Backend & API Contract

RecallLens runs on Flask + Pydantic + Google OR-Tools CP-SAT (`ortools`). Local investigations persist in SQLite (`instance/recall.sqlite3`) or optionally Supabase PostgreSQL with row-level access policies.

## Core Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/scenarios` | List the 4 pre-loaded factory scenarios |
| `POST` | `/api/analyze` | Stateless OR-Tools CP-SAT analysis (`case`, `evidence?`, `rank_by?`, `staff_count?`) |
| `POST` | `/api/reveal` | Apply a revealed record (persisted or stateless) and recompute scope + parallel plan |
| `POST` | `/api/diagnose` | Compute Minimal Unsatisfiable Core (MUS) conflict diagnosis |
| `POST` | `/api/benchmark` | Run 10–200 (default 50) randomized recall trials (`include_cip?`, `seed?`) |
| `POST` | `/api/notice` | Generate FSSAI-aligned Targeted Recall Notice with offline SVG QR code |
| `POST` | `/api/adversarial/start` | Plant hidden ground truth and mask records for live Judge Adversarial testing |
| `POST` | `/api/paperwork/extract` | Extract fields via Gemini Vision (with automatic RapidOCR + regex/PDF fallback) |
| `POST` | `/api/cases/{id}/scan` | Scan uploaded sheet with RapidOCR / ONNX and return a signed preview + receipt |
| `GET` | `/check` & `/api/check` | Public shopkeeper batch-status lookup (`?code=...&lot=...`) without PII exposure |
| `POST` | `/api/cases` | Create a persisted investigation (returns `share_code` + initial analysis) |
| `GET` | `/api/cases` / `/api/cases/{id}` | List or retrieve persisted case (`?offset=`, `?rank_by=`, `?staff_count=`) |
| `POST` | `/api/cases/{id}/preview` | Preview evidence impact without mutating state |
| `POST` | `/api/cases/{id}/evidence` | Submit verified evidence (revision-checked; optional `receipt`; HTTP 409 includes `conflict_diagnosis`) |
| `POST` | `/api/cases/{id}/undo` | Append undo event and restore previous evidence |
| `GET` | `/api/cases/{id}/distribution.csv` | Export formula-escaped distribution CSV |
| `GET` | `/api/cases/{id}/notice` | Generate Targeted Recall Notice + SVG QR for a persisted case |

## Record Keys & Evidence Values

- `mixer`: list of run IDs that directly consumed the contaminated raw batch (`["R1"]`)
- `shift`: list of shifts that directly consumed the contaminated raw batch (`["Morning"]`)
- `dispatch:{shipment_id}`: single origin run ID for an ambiguous shipment (`["R1"]`)
- `cip:{edge_id}`: `["cleaned"]` or `["not_cleaned"]`
- `rework:{edge_id}`: `["reworked"]` or `["no_rework"]`
- `values: null`: marks a document illegible/missing while preserving all feasible histories

## Model & Safety Invariants

- **Direct vs. Transitive Contamination**: Raw mass balance (`affected_count`, `consumed_grams`, `min_grams`, `max_grams`) constrains `direct_used[r]` only; CIP carryover (`not_cleaned`) and rework (`reworked`) propagate `contaminated[r]` transitively across a verified DAG (cycles rejected with HTTP 422).
- **Zero-False-Negative Certification**: Every excluded shipment is independently provably `cp_model.INFEASIBLE` in `verify_shipment_reachability_cpsat`. Exceeding the 50,000-history limit raises HTTP 422 (`search_limit`) rather than publishing a partial scope.
