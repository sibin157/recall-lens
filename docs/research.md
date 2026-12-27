# RecallLens research and design notes

## Where the tool fits

India's Food Safety and Standards (Food Recall Procedure) Regulations, 2017, regulation 6, require distribution records linking suppliers and customers to product and batch details. Once a food business operator learns that food requires recall, it must initiate the recall and submit Schedule I information immediately, within 24 hours at the latest. Distribution of the food under recall must stop without waiting for instructions. The investigation should run alongside those actions. [FSSAI regulations, regulation 6](https://www.fssai.gov.in/upload/uploadfiles/files/Gazettte_Notification_Food_Recall_25_01_2017.pdf#page=14)

FSSAI's guidance asks for a distribution list by product and lot, including recipient names, addresses, contacts, phone numbers and account types. The proposed export should also carry the shipment ID, dispatch date, packet count, finished lot and evidence behind each inclusion. Flag missing recipient details explicitly. [FSSAI recall guidelines, step 6](https://fssai.gov.in/upload/uploadfiles/files/Guidelines_Food_Recall_28_11_2017.pdf#page=6)

The 18 March 2026 order directs food businesses to create their recalls and record subsequent actions in FoSCoS. RecallLens would prepare evidence for the investigator to review and use in that workflow. [FSSAI implementation order](https://www.fssai.gov.in/docs/food-law/advisory/69bbb3b762053Order%20dt.%2018.03.2026_Implementation%20of%20Food%20Recall%20functionality%20in%20FoSCoS.pdf) · [FoSCoS recall portal](https://foscos.fssai.gov.in/food-recall)

## What makes the project distinct

Trustwell's FoodLogiQ already supports lot-level tracing, targeted holds and mock recalls. The specific question to demonstrate at Openverse is how to choose between two missing documents when several routes fit the records. Show the worst possible remaining packet count for each choice and the evidence that produces it. [FoodLogiQ Recall](https://www.trustwell.com/products/foodlogiq/recall/)

For the first prototype, model ingredient lots, production runs, finished lots and dispatch lines. A run may feed several dispatches. Count each dispatch line once even if multiple paths lead to it. Real factories may also split, mix or reprocess lots. A factory with untracked rework or carryover needs a broader model before it can rely on exclusions. [GS1 Global Traceability Standard, transformations](https://www.gs1.org/docs/traceability/Global_Traceability_Standard.pdf#page=19)

## How to calculate the ranking

Use a small, finite set of histories for the demo. Each history assigns the suspect lot to runs consistent with the known quantities, times and records. For each dispatch line, track whether it appears in every history, some histories or none. The initial scope is the union of all possible lines. This follows the possible-worlds approach to incomplete data. [Explainable Certain Answers](https://ijcai.org/proceedings/2018/233)

1. For each candidate document, group histories by the answer the investigator would read.
2. Within each group, take the union of dispatch lines and sum their packet counts.
3. Take the largest group total as the worst-case remaining scope. Subtract it from the current scope to get the guaranteed reduction.
4. Rank by largest guaranteed reduction. Show ties and the answer that produces each worst case. Repeat after each verified entry.

The union matters because investigators must cover every route consistent with the answer they receive. In the [four-run example](../README.md#the-first-investigation), each individual history involves 2,500 packets, yet a morning shift entry leaves 5,000 in scope.

## Cases to validate before the demo

| Change to the example | Expected result |
| --- | --- |
| Exactly two runs used S17, and the shift log lists both shifts | Six possible pairs. A morning and afternoon entry leaves all four runs possible. The shift log guarantees zero reduction. A complete mixer log identifies the pair and leaves 5,000 packets. |
| Mixer entry can be illegible | If an unreadable entry could occur in any history, it leaves 10,000 packets in scope. Show the original 7,500 reduction only for a complete, readable log. |
| One run ships to two recipients | Include both lines and count each once. |
| A new entry contradicts every history | Flag the conflict and preserve the previous scope for review. |
| A shipment has no recorded origin | Keep it in scope until evidence rules out the suspect lot. |

For the first build, compare exhaustive enumeration against hand-calculated cases. For larger inputs, evaluate OR-Tools CP-SAT with integer quantities and explicit stock balances. A solver can find a witness for a possible route, but exclusion needs proof of infeasibility. A timeout or incomplete search must preserve unresolved shipments and withhold any unproven guarantee. [CP-SAT solver statuses](https://developers.google.com/optimization/cp/cp_solver/)

The demo measures packets removed from investigative scope. Actual savings and time saved require a factory trial with retrieval times, document quality and disposition costs.
