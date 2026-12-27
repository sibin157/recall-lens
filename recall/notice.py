from datetime import datetime, timezone
from uuid import uuid4

from .models import Case


def build_recall_notice(case: Case, result: dict, notice_ref: str | None = None) -> dict:
    issued_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    ref = notice_ref or f"RL-{case.lot}-{uuid4().hex[:6].upper()}"
    lots_by_run = {run.id: run.lot for run in case.runs}

    in_scope_rows = []
    missing_contact_ids = []
    cities = []
    confirmed_packets = 0
    possible_packets = 0

    for item in result.get("distribution", []):
        origins = item.get("possible_origins", [])
        finished_lots = sorted({lots_by_run[rid] for rid in origins if rid in lots_by_run})
        exposure = item.get("exposure", "possible")
        if exposure == "confirmed":
            confirmed_packets += item["packets"]
        else:
            possible_packets += item["packets"]
        if item["destination"] not in cities:
            cities.append(item["destination"])
        missing_fields = [
            field for field in ("recipient", "address", "phone")
            if not item.get(field)
        ]
        if missing_fields:
            missing_contact_ids.append(item["id"])
        in_scope_rows.append({
            "shipment_id": item["id"],
            "destination_city": item["destination"],
            "packets": item["packets"],
            "exposure": exposure.upper(),
            "finished_lots": finished_lots,
            "possible_origin_runs": origins,
            "recipient": item.get("recipient") or "UNRECORDED — VERIFY DISPATCH LEDGER",
            "address": item.get("address") or "UNRECORDED",
            "phone": item.get("phone") or "UNRECORDED",
            "account_type": item.get("account_type") or "Distributor / Retailer",
            "missing_contact_fields": missing_fields,
        })

    cleared_rows = [
        {
            "shipment_id": s["id"],
            "destination_city": s["destination"],
            "packets": s["packets"],
            "status": "CLEARED (0 valid histories)",
        }
        for s in result.get("cleared_shipments", [])
    ]

    total_packets = result.get("total_packets", sum(s.packets for s in case.shipments))
    packets_in_scope = result.get("packets_in_scope", sum(r["packets"] for r in in_scope_rows))
    packets_spared = result.get("packets_spared", total_packets - packets_in_scope)

    lines = [
        "======================================================================",
        f"URGENT FOOD RECALL NOTICE · REF: {ref}",
        "Regulatory Basis: FSSAI Food Safety & Standards (Food Recall Procedure) Regs 2017 (Reg. 6 / Schedule I)",
        f"Issued: {issued_at} | Decision Engine: {result.get('solver_engine', 'OR-Tools CP-SAT')}",
        "======================================================================",
        "",
        f"CONTAMINATED INGREDIENT : {case.ingredient}",
        f"SOURCE INGREDIENT LOT   : {case.lot}",
        f"FACTORY / UNIT          : {case.factory or 'Manufacturing Unit'}",
        f"PACKETS UNDER RECALL    : {packets_in_scope:,} packets across {len(in_scope_rows)} shipment(s) ({len(cities)} cities)",
        f"  - Confirmed Affected  : {confirmed_packets:,} packets",
        f"  - Potentially Affected: {possible_packets:,} packets (Zero-False-Negative safeguard)",
        f"SAFE STOCK SPARED       : {packets_spared:,} packets cleared (0 feasible contamination paths)",
        "",
        "IMMEDIATE ACTION REQUIRED FOR DISTRIBUTORS & SHOPKEEPERS:",
        "1. STOP distribution and retail sale of the listed Shipment IDs / Finished Lots immediately.",
        "2. QUARANTINE all unsold packets separately with clear 'DO NOT SELL - UNDER RECALL' signage.",
        "3. REPORT quarantined stock quantities within 24 hours for FSSAI FoSCoS Schedule I filing.",
        "",
        "AFFECTED SHIPMENTS IN SCOPE:",
        "----------------------------------------------------------------------",
    ]
    for row in in_scope_rows:
        lots_str = ", ".join(row["finished_lots"]) or "Pending"
        runs_str = ", ".join(row["possible_origin_runs"])
        lines.extend([
            f"[{row['exposure']}] Shipment {row['shipment_id']} -> {row['destination_city']} ({row['packets']:,} packets)",
            f"  Finished Lot(s): {lots_str} | Candidate Run(s): {runs_str}",
            f"  Recipient: {row['recipient']} | Phone: {row['phone']}",
            f"  Address  : {row['address']}",
        ])
        if row["missing_contact_fields"]:
            lines.append(f"  [!] Missing FSSAI Schedule I fields: {', '.join(row['missing_contact_fields'])}")
        lines.append("")

    if cleared_rows:
        lines.append("CLEARED SHIPMENTS (EXEMPT FROM RECALL — SAFE TO RETAIN ON SHELF):")
        lines.append("----------------------------------------------------------------------")
        for row in cleared_rows:
            lines.append(f"  [CLEARED] Shipment {row['shipment_id']} -> {row['destination_city']} ({row['packets']:,} packets)")
        lines.append("")

    if missing_contact_ids:
        lines.append(
            f"COMPLIANCE WARNING: {len(missing_contact_ids)} shipment(s) lack complete FSSAI recipient details "
            f"({', '.join(missing_contact_ids)}). Retrieve customer contact sheet before FoSCoS submission."
        )

    return {
        "notice_ref": ref,
        "issued_at": issued_at,
        "ingredient": case.ingredient,
        "lot": case.lot,
        "factory": case.factory,
        "packets_in_scope": packets_in_scope,
        "packets_spared": packets_spared,
        "confirmed_packets": confirmed_packets,
        "possible_packets": possible_packets,
        "affected_cities": cities,
        "shipments_in_scope": in_scope_rows,
        "cleared_shipments": cleared_rows,
        "missing_contact_shipments": missing_contact_ids,
        "notice_text": "\n".join(lines),
    }
