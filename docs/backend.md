# RecallLens backend

The local Flask API stores investigations in SQLite. Each update checks the caller's revision and the proposed evidence before saving. A conflicting or stale update returns HTTP 409, preserving the previous scope. Undo appends an event and restores the previous evidence.

## Try the adaptive plan

The [sample case](../examples/ambiguous-dispatch.json) has four runs and four shipments. The ingredient balance allows either R1 or R3 to have used the lot. Each shipment could have come from either run in its shift. Production capacities force shipments within each shift to have different origins.

With the server running, use PowerShell from the repository root.

```powershell
$base = "http://127.0.0.1:5000/api/cases"
$case = Invoke-RestMethod -Method Post -Uri $base -ContentType application/json -InFile examples/ambiguous-dispatch.json
$case.result.two_step_plan | ConvertTo-Json -Depth 6
$url = "$base/$($case.id)"
$first = Invoke-RestMethod -Method Post -Uri "$url/evidence" -ContentType application/json -Body '{"revision":0,"record":"mixer","values":["R1"]}'
$second = Invoke-RestMethod -Method Post -Uri "$url/evidence" -ContentType application/json -Body '{"revision":1,"record":"dispatch:D1","values":["R1"]}'
$second.result.distribution | ConvertTo-Json -Depth 6
```

Eight histories fit the initial records. The mixer log reduces the scope from 10,000 to at most 5,000 packets. If it identifies R1, retrieve D1's dispatch record. If it identifies R3, retrieve D3's record. Either branch leaves at most 2,500 packets. The commands above take the first branch and identify Kochi.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/cases` | Create a case from JSON and return the first analysis |
| GET | `/api/cases` | List saved investigations |
| GET | `/api/cases/{id}` | Retrieve the case, events, active evidence and analysis |
| POST | `/api/cases/{id}/evidence` | Submit a record with the current revision |
| POST | `/api/cases/{id}/preview` | Test the same payload without saving it or advancing the revision |
| POST | `/api/cases/{id}/scan` | Read a document and preview its effect |
| POST | `/api/cases/{id}/undo` | Undo the last active entry with `{"revision":2}` |
| GET | `/api/cases/{id}/distribution.csv` | Export the current in-scope shipments |

Each analysis includes the union of possible shipments, the packet total, and two example histories when available. Use `?offset=1` on the case endpoint to select another first history. For each possible shipment, the response also includes a history showing exposure and a history showing its absence. Confirmed exposure means the shipment contains the investigated lot in every modeled history.

## Scanning a record

Send a multipart request with `image`, `record` and `revision`. The response includes the extracted values, normalized image boxes, recognition scores, preview and a signed receipt. The score measures text recognition, not the probability of exposure. Review the original sheet and confirm completeness. Submit the same record, revision and values with the receipt to the evidence endpoint. The receipt binds the fields to the case and expires after 15 minutes. A changed entry, expired receipt or stale revision fails before the database update. Manual entries can omit the receipt.

## Input and assumptions

- Provide `ingredient`, `lot`, `runs`, `shipments`, and at least one of `affected_count` or `consumed_grams`. The latter is the amount used in the modeled runs after accounting for remaining stock and waste.
- Each run has a unique `id`, a `shift`, and a finished `lot`. Optional `used` fixes whether the lot was used. The inclusive `min_grams` and `max_grams` apply when used. Optional `capacity` caps the number of packets shipped from the run. Unshipped stock is allowed.
- Each shipment has a unique `id`, `destination`, and positive integer `packets`. Supply `candidates` to constrain its origin. Omit that field to consider every run. Each shipment comes from one run. Split mixed dispatches into separate lines. Optional `recipient`, `address` and `phone` appear in the CSV.
- A `mixer` entry lists all affected run IDs. A `shift` entry lists all affected shifts. A `dispatch:{id}` entry gives one source run ID for a shipment with an uncertain origin. Use `values: null` for an unreadable document. This preserves every current history.
- Add record IDs to `possibly_unreadable` when retrieval could fail. The ranking then includes a failure outcome with zero reduction for those records.

The solver enumerates affected run sets and feasible shipment assignments. It checks integer stock intervals and returns one feasible allocation per route. Different allocations with identical routes count as one history. The analysis assumes complete coverage of relevant runs and shipments, and excludes unmodeled paths such as carryover and rework.

For each answer, the solver counts each shipment in the union once. The largest remaining packet count is the worst case. The two-step plan minimizes that worst case across every first answer, choosing a second document separately for each branch. A null second document means no further guaranteed reduction.

The backend uses OR-Tools CP-SAT to enumerate feasible assignments for up to 16 runs and 64 shipments. It returns HTTP 422 with `search_limit` if the search exceeds 50,000 histories or cannot certify completeness. No partial scope is published. When the two-step calculation exceeds its separate work limit, `planning_limited` is true and the complete single-document ranking remains available.

Set `rank_by=worst_packets` to minimize the largest remaining scope, or `rank_by=priority` for guaranteed reduction per retrieval minute. The case definition accepts `retrieval_times` in minutes and optional `record_labels` keyed by document ID. The two-step plan minimizes remaining packets.
