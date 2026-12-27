# RecallLens

**Openverse hackathon · Project brief**

Which missing factory record should a food safety officer retrieve first?

RecallLens is a proposed web app for investigators tracing a suspect ingredient lot through production runs and dispatches. It keeps every shipment that could contain the ingredient in view, shows how different histories fit the same evidence, and ranks missing records by how much they can narrow the investigation in the worst case.

## The first investigation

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

## Proposed demo

1. Load the synthetic factory case and select S17.
2. Inspect the distribution list and compare two possible routes from ingredient lot to recipient.
3. Open the record ranking and inspect the packet counts for every possible answer.
4. Enter a verified log entry, recalculate the scope and export the distribution list for review.

The guarantee depends on the accuracy of the records, the completeness of the modeled routes and the information each document can actually reveal. A missing route or an unresolved contradiction should trigger review before any shipment is excluded.

[Research, assumptions and validation plan](docs/research.md)
