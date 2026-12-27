# RecallLens

**Openverse hackathon · Local investigation app**

Which missing factory record should a food safety officer retrieve first?

RecallLens is a web app for investigators tracing a suspect ingredient lot through production runs and dispatches. It keeps every shipment that could contain the ingredient in view, shows how different histories fit the same evidence, and ranks missing records by how much they can narrow the investigation in the worst case.

## Run locally

With Python 3.10 or newer, run the following commands in the project folder.

```sh
python -m pip install -r requirements.txt
python server.py
```

Open [RecallLens](http://127.0.0.1:5000/). By default the server saves cases and evidence in `instance/recall.sqlite3`. Refreshing the tab restores the current investigation. For account-specific storage and sign-in, see [Supabase setup](docs/supabase.md).

Opening `index.html` directly also runs the original offline demo with in-memory cases.

Choose **New case** to enter a known number of affected runs and up to 16 production runs. Use one line per dispatch in the format `R1, Morning, F101, Kochi, 2500`. Repeat the run ID for split shipments. Use consistent IDs and shift names, with one finished lot per run.

For uncertain origins and ingredient quantities, use **New case → Import a case JSON file** with the [example case](examples/ambiguous-dispatch.json). The [backend guide](docs/backend.md) explains the fields.

Run the checks with `python -m unittest discover -s tests -v`. Install `pgserver==0.1.4` for the additional isolated PostgreSQL tests.

## Live demo

**Geography** shows possible links from production runs to city destinations. The run markers are schematic. Dotted paths indicate possible exposure and solid paths indicate confirmed exposure. Select a city to inspect the evidence. **Production** shows the lot, runs and dispatches, including cases with unknown or repeated destinations. The map uses [Natural Earth land](https://www.naturalearthdata.com/downloads/50m-physical-vectors/50m-land/) and [populated places](https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-populated-places/). The locally bundled Manrope and IBM Plex Mono fonts include their OFL licenses in `assets/`.

The [default case](examples/ambiguous-dispatch.json) starts with 10,000 packets and eight feasible histories. It tracks one kilogram of spice lot S17. The two morning shipments could have come from either morning run. The afternoon shipments have the same ambiguity.

1. Choose **AI scan · S17**, then **Scan Mixer log → Try wrong lot**. The model reads S99 and the server rejects the mismatch.
2. Choose **Scan demo sheet**. RapidOCR reads S17 and R1. Check the highlighted fields and select **Verify and apply**. Kochi and Chennai remain in scope.
3. Scan dispatch D1. The sheet identifies R2 as the source for Kochi. R2 only produced 2,500 packets, so it has no capacity left for Chennai. The solver identifies R1 as the source of Chennai's shipment.
4. Verify the second sheet. Two histories still fit because the unrelated afternoon origins can swap. Both histories agree that the 2,500 packets sent to Chennai contain S17.
5. Review the extracted fields in **Evidence log** and download the distribution list. Use **Reset demo** for a new investigation.

Select a possible destination to see histories with and without exposure. The suggested second record changes if the mixer log reveals R3. Try that branch manually and scan the D3 demo sheet.

## Other investigation modes

- **Time-weighted** ranks documents by guaranteed reduction per minute of estimated retrieval time. **Raw scope** ranks by the smallest worst-case packet count. The mustard oil scenario shows why these can differ.
- **Challenge** hides records in a synthetic case and compares the evolving distribution list with a planted history.
- **Benchmark** runs seeded simulations against chronological and random document selection. Its results describe those synthetic trials.
- **Paperwork** extracts candidate fields from photos, text and text-based PDFs for review. **Recall notice** prepares a draft for an investigator to check.

## Document recognition

The server runs [RapidOCR](https://github.com/RapidAI/RapidOCR) locally through ONNX Runtime. The demo sheets are synthetic JPEGs. For uploaded JPEG, PNG or WebP images, use a clear printed heading and one line per field. The upload limit is 6 MB including form data and the image limit is 16 megapixels.

| Heading | Identifier | Value |
| --- | --- | --- |
| MIXER LOG | LOT: S17 | RUN: R1 |
| SHIFT LOG | LOT: S17 | SHIFT: Morning |
| DISPATCH LOG | DISPATCH: D1 | RUN: R2 |

List multiple values on the same line, separated by commas. The scanner requires matching IDs and legible fields. A person must verify the entire record before applying it. For incomplete or unreadable documents, select **Enter manually → Unreadable** to preserve the scope. The app saves the matched text and file digest with accepted evidence. The image itself stays out of the database.

## Original fixed-origin example

A factory shipped four runs of 2,500 packets each. Stock reconciliation establishes that exactly one run used spice lot S17. The dispatch register is intact, but the shift and mixer logs are missing.

| Run | Shift | Destination | Packets |
| --- | --- | --- | ---: |
| R1 | Morning | Kochi | 2,500 |
| R2 | Morning | Chennai | 2,500 |
| R3 | Afternoon | Bengaluru | 2,500 |
| R4 | Afternoon | Hyderabad | 2,500 |

All 10,000 packets are initially in scope. One valid history puts S17 in R1 and another puts it in R2. Both fit the same paperwork. The investigator needs to consider R3 and R4 too.

| Record to retrieve | What it reveals | Largest remaining scope | Guaranteed reduction |
| --- | --- | ---: | ---: |
| Shift log | Morning or afternoon | 5,000 | 5,000 |
| Mixer log | Exact run ID | 2,500 | 7,500 |

**Retrieve the mixer log first.** If it identifies R2, the remaining scope is the 2,500 packets sent to Chennai. If it is unavailable, a morning shift entry still narrows the list to Kochi and Chennai.

The guarantee depends on the accuracy of the records, the completeness of the modeled routes and the information each document can actually reveal. A missing route or an unresolved contradiction should trigger review before any shipment is excluded.

[Research, assumptions and validation plan](docs/research.md)
