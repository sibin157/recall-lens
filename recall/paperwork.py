import base64
import json
import os
import re
import struct
import zlib

import requests

from .models import Case
from .vision import ScanError, read_image


def _extract_pdf_text(raw: bytes) -> str:
    """Extract literal text operators from uncompressed or FlateDecode PDF streams."""
    chunks: list[bytes] = [raw]
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, flags=re.S):
        stream_data = match.group(1)
        try:
            chunks.append(zlib.decompress(stream_data))
        except zlib.error:
            chunks.append(stream_data)

    extracted: list[str] = []
    for chunk in chunks:
        for block in re.findall(rb"BT(.*?)ET", chunk, flags=re.S):
            for lit in re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", block):
                decoded = lit.replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
                extracted.append(decoded.decode("utf-8", errors="ignore"))
    if extracted:
        return "\n".join(extracted)
    return raw.decode("latin-1", errors="ignore")


def _extract_png_text(raw: bytes) -> str:
    """Extract PNG tEXt / zTXt metadata chunks if present."""
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return ""
    pos = 8
    texts: list[str] = []
    while pos + 8 <= len(raw):
        length = struct.unpack(">I", raw[pos:pos + 4])[0]
        ctype = raw[pos + 4:pos + 8]
        data = raw[pos + 8:pos + 8 + length]
        if ctype == b"tEXt" and b"\x00" in data:
            _, val = data.split(b"\x00", 1)
            texts.append(val.decode("utf-8", errors="ignore"))
        elif ctype == b"zTXt" and b"\x00\x00" in data:
            _, rest = data.split(b"\x00\x00", 1)
            try:
                texts.append(zlib.decompress(rest).decode("utf-8", errors="ignore"))
            except zlib.error:
                pass
        elif ctype == b"IEND":
            break
        pos += 12 + length
    return "\n".join(texts)


def _guess_mime(filename: str, content: bytes) -> str:
    lower = (filename or "").lower()
    if lower.endswith(".pdf") or content.startswith(b"%PDF"):
        return "application/pdf"
    if lower.endswith(".png") or content.startswith(b"\x89PNG"):
        return "image/png"
    if lower.endswith((".jpg", ".jpeg")) or content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if lower.endswith(".webp") or (len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"):
        return "image/webp"
    return "text/plain"


def extract_text_from_upload(filename: str, content: bytes) -> tuple[str, str]:
    mime = _guess_mime(filename, content)
    if mime == "application/pdf":
        return _extract_pdf_text(content), "pdf"
    if mime.startswith("image/"):
        try:
            lines = read_image(content)
            if lines:
                return "\n".join(line["text"] for line in lines), "image"
        except (ScanError, ImportError, OSError):
            pass
        if mime == "image/png":
            return _extract_png_text(content), "image"
        ascii_notes = re.findall(rb"[A-Za-z0-9:,\.\-\s]{8,}", content)
        snippet = " ".join(x.decode("ascii", errors="ignore") for x in ascii_notes[:25])
        return snippet if any(k in snippet.lower() for k in ("lot", "run", "shift", "mixer", "cip", "rework")) else "", "image"
    return content.decode("utf-8", errors="replace"), "text"


def _regex_extract_paperwork(
    case: Case,
    *,
    filename: str = "",
    raw_bytes: bytes = b"",
    text_override: str = "",
    fallback_reason: str | None = None,
) -> dict:
    extracted_text, source_kind = (
        (text_override, "text") if text_override.strip() else extract_text_from_upload(filename, raw_bytes)
    )
    cleaned = re.sub(r"\s+", " ", extracted_text).strip()
    upper = cleaned.upper()

    lot_match = re.search(
        r"(?:INGREDIENT\s+LOT|BATCH\s+LOT|BATCH|LOT)\s*[:#\-]?\s*([A-Z0-9\-]{2,20})",
        upper,
    )
    detected_lot = lot_match.group(1) if lot_match else (case.lot if case.lot.upper() in upper else None)

    run_ids_found: list[str] = []
    for run in case.runs:
        pat = re.escape(run.id.upper()).replace(r"\ ", r"\s*")
        relaxed = re.sub(r"([A-Z]+)(\d+)", r"\1\\s*\2", run.id.upper())
        if re.search(rf"(?<![A-Z0-9])(?:{pat}|{relaxed})(?![A-Z0-9])", upper):
            run_ids_found.append(run.id)

    shifts_found: list[str] = []
    seen_shifts: list[str] = []
    for run in case.runs:
        if run.shift not in seen_shifts:
            seen_shifts.append(run.shift)
    for shift_name in seen_shifts:
        if re.search(rf"\b{re.escape(shift_name.upper())}\b", upper):
            shifts_found.append(shift_name)

    shipments_found: list[str] = []
    for s in case.shipments:
        if len(s.candidates or case.runs) > 1 and re.search(rf"\b{re.escape(s.id.upper())}\b", upper):
            shipments_found.append(s.id)

    cip_match = None
    for edge in case.cip_edges:
        if re.search(rf"\b{re.escape(edge.edge_id.upper())}\b", upper) or (
            edge.from_run_id.upper() in upper and edge.to_run_id.upper() in upper and "CIP" in upper
        ):
            cip_match = edge
            break

    rw_match = None
    for edge in case.rework_edges:
        if re.search(rf"\b{re.escape(edge.edge_id.upper())}\b", upper) or (
            edge.from_run_id.upper() in upper and edge.to_run_id.upper() in upper and "REWORK" in upper
        ):
            rw_match = edge
            break

    qty_match = re.search(r"(\d+(?:\.\d+)?)\s*(KG|GRAMS|GRAM|G|PACKETS|PKTS)\b", upper)
    detected_quantity = f"{qty_match.group(1)} {qty_match.group(2).lower()}" if qty_match else None

    has_cip_kw = any(k in upper for k in ("CIP", "SANITIZ", "WASH", "RINSE", "CLEANING"))
    has_rw_kw = any(k in upper for k in ("REWORK", "TRIMMING", "LEFTOVER", "REBLEND"))
    has_dispatch_kw = any(k in upper for k in ("DISPATCH", "GATE PASS", "CHALLAN", "SHIPMENT"))
    has_mixer_kw = any(k in upper for k in ("MIXER", "BLENDER", "BATCH SHEET", "KETTLE", "PRESS"))
    has_shift_kw = any(k in upper for k in ("SHIFT", "SUPERVISOR", "HANDOVER", "ROSTER"))

    target_id = None
    record_key = "mixer"
    if (has_cip_kw or cip_match) and case.cip_edges:
        edge = cip_match or case.cip_edges[0]
        record_type = "cip"
        target_id = edge.edge_id
        record_key = f"cip:{edge.edge_id}"
        if any(k in upper for k in ("NOT CLEAN", "NOT_CLEANED", "SKIPPED", "DIRTY", "FAILED", "UNWASHED")):
            proposed_value = ["not_cleaned"]
        elif any(k in upper for k in ("CLEANED", "PASS", "VERIFIED", "SANITIZED", "OK")):
            proposed_value = ["cleaned"]
        else:
            proposed_value = []
    elif (has_rw_kw or rw_match) and case.rework_edges:
        edge = rw_match or case.rework_edges[0]
        record_type = "rework"
        target_id = edge.edge_id
        record_key = f"rework:{edge.edge_id}"
        if any(k in upper for k in ("NO REWORK", "NO_REWORK", "NONE", "DISCARDED", "ZERO REWORK")):
            proposed_value = ["no_rework"]
        elif any(k in upper for k in ("REWORKED", "USED TRIMMINGS", "ADDED BACK", "BLENDED IN")):
            proposed_value = ["reworked"]
        else:
            proposed_value = []
    elif (has_dispatch_kw or shipments_found) and shipments_found and run_ids_found:
        record_type = "dispatch"
        target_id = shipments_found[0]
        record_key = f"dispatch:{shipments_found[0]}"
        proposed_value = [run_ids_found[0]]
    elif has_mixer_kw or (run_ids_found and not has_shift_kw):
        record_type = "mixer"
        record_key = "mixer"
        proposed_value = run_ids_found
    elif has_shift_kw or shifts_found:
        record_type = "shift"
        record_key = "shift"
        proposed_value = shifts_found
    else:
        record_type = "unknown" if not cleaned else "mixer"
        record_key = "mixer"
        proposed_value = run_ids_found or shifts_found

    if proposed_value and detected_lot == case.lot.upper():
        confidence = "high"
        conf_score = 0.88
    elif proposed_value:
        confidence = "medium"
        conf_score = 0.68
    else:
        confidence = "manual_review"
        conf_score = 0.35

    fields = []
    if detected_lot:
        fields.append({"name": "batch_lot", "value": detected_lot, "confidence": 0.9 if detected_lot == case.lot.upper() else 0.65})
    if proposed_value:
        fields.append({"name": "proposed_value", "value": ", ".join(proposed_value), "confidence": conf_score})
    if detected_quantity:
        fields.append({"name": "quantity", "value": detected_quantity, "confidence": 0.8})

    warnings = []
    if source_kind == "image" and not cleaned:
        warnings.append("No readable text extracted from image; verify manually.")
    elif conf_score < 0.75:
        warnings.append("Double-check handwriting or document key before applying to the CP-SAT solver.")

    return {
        "filename": filename or "uploaded-paperwork",
        "source_kind": source_kind,
        "extraction_engine": "regex_fallback",
        "fallback_reason": fallback_reason,
        "requires_human_verification": True,
        "needs_manual_transcription": source_kind == "image" and not cleaned,
        "record_type": record_type,
        "target_id": target_id,
        "record_key": record_key,
        "proposed_value": proposed_value,
        "suggested_values": proposed_value,
        "detected_lot": detected_lot,
        "lot_matches_case": (detected_lot or "").upper() == case.lot.upper() if detected_lot else None,
        "detected_run_ids": run_ids_found,
        "detected_shifts": shifts_found,
        "detected_quantity": detected_quantity,
        "confidence": confidence,
        "fields": fields,
        "raw_transcript": cleaned[:1200],
        "raw_excerpt": cleaned[:400],
        "warnings": warnings,
    }


def _vision_extract_gemini(
    case: Case,
    *,
    filename: str,
    raw_bytes: bytes,
    text_override: str = "",
) -> dict:
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        return _regex_extract_paperwork(
            case, filename=filename, raw_bytes=raw_bytes, text_override=text_override,
            fallback_reason="GEMINI_API_KEY not configured",
        )

    mime = _guess_mime(filename, raw_bytes)
    model = (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    context_summary = {
        "ingredient": case.ingredient,
        "lot": case.lot,
        "runs": [{"id": r.id, "shift": r.shift, "mixer_id": r.mixer_id} for r in case.runs],
        "shipments": [{"id": s.id, "destination": s.destination, "candidates": s.candidates} for s in case.shipments],
        "cip_edges": [{"edge_id": e.edge_id, "mixer_id": e.mixer_id, "from": e.from_run_id, "to": e.to_run_id} for e in case.cip_edges],
        "rework_edges": [{"edge_id": e.edge_id, "from": e.from_run_id, "to": e.to_run_id} for e in case.rework_edges],
    }
    prompt = (
        "You are extracting structured food-safety paperwork evidence for RecallLens. "
        "Map handwritten or messy log values to canonical IDs from this active case context:\n"
        f"{json.dumps(context_summary)}\n\n"
        "Return strict JSON with keys:\n"
        "- record_type: 'shift' | 'mixer' | 'dispatch' | 'cip' | 'rework' | 'unknown'\n"
        "- target_id: edge_id or shipment_id if dispatch/cip/rework, else null\n"
        "- record_key: canonical key ('mixer', 'shift', 'dispatch:<id>', 'cip:<edge_id>', or 'rework:<edge_id>')\n"
        "- proposed_value: array of canonical string values (for cip: ['cleaned'] or ['not_cleaned']; for rework: ['reworked'] or ['no_rework']; for mixer/dispatch: run IDs; for shift: shift names; null if unreadable)\n"
        "- detected_lot: string or null\n"
        "- detected_quantity: string or null\n"
        "- fields: array of {name, value, confidence (0.0-1.0), note}\n"
        "- raw_transcript: verbatim text read from the document\n"
        "- warnings: array of strings for smudges, crossed-out numbers, or illegible fields\n"
    )

    parts: list[dict] = [{"text": prompt}]
    if text_override.strip() or mime == "text/plain":
        text_body = text_override.strip() or raw_bytes.decode("utf-8", errors="replace")
        parts.append({"text": f"DOCUMENT TEXT:\n{text_body}"})
    else:
        parts.append({
            "inline_data": {
                "mime_type": mime,
                "data": base64.b64encode(raw_bytes).decode("ascii"),
            }
        })

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        resp = requests.post(
            url,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            json={
                "contents": [{"parts": parts}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
            },
            timeout=15,
        )
        if resp.status_code != 200:
            return _regex_extract_paperwork(
                case, filename=filename, raw_bytes=raw_bytes, text_override=text_override,
                fallback_reason=f"Vision API HTTP {resp.status_code}",
            )
        body = resp.json()
        raw_json = body["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw_json)
        if not isinstance(parsed, dict):
            raise ValueError("Vision output is not a JSON object")
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
        return _regex_extract_paperwork(
            case, filename=filename, raw_bytes=raw_bytes, text_override=text_override,
            fallback_reason=f"Vision API fallback: {type(exc).__name__}",
        )

    record_type = str(parsed.get("record_type") or "unknown")
    if record_type not in {"shift", "mixer", "dispatch", "cip", "rework", "unknown"}:
        record_type = "unknown"
    target_id = parsed.get("target_id")
    record_key = str(parsed.get("record_key") or (
        f"{record_type}:{target_id}" if target_id and record_type in {"dispatch", "cip", "rework"} else record_type
    ))
    raw_prop = parsed.get("proposed_value")
    if raw_prop is None:
        proposed_value = None
    elif isinstance(raw_prop, list):
        proposed_value = [str(v).strip() for v in raw_prop if str(v).strip()]
    else:
        proposed_value = [str(raw_prop).strip()] if str(raw_prop).strip() else []

    fields = parsed.get("fields") if isinstance(parsed.get("fields"), list) else []
    warnings = [str(w) for w in (parsed.get("warnings") or [])]
    transcript = str(parsed.get("raw_transcript") or "")
    detected_lot = parsed.get("detected_lot")
    min_conf = min((float(f.get("confidence", 0.7)) for f in fields if isinstance(f, dict)), default=0.8)
    confidence = "high" if min_conf >= 0.85 else ("medium" if min_conf >= 0.65 else "manual_review")

    return {
        "filename": filename or "uploaded-paperwork",
        "source_kind": "pdf" if mime == "application/pdf" else ("image" if mime.startswith("image/") else "text"),
        "extraction_engine": "vision_llm",
        "fallback_reason": None,
        "requires_human_verification": True,
        "needs_manual_transcription": proposed_value is None or not proposed_value,
        "record_type": record_type,
        "target_id": target_id,
        "record_key": record_key,
        "proposed_value": proposed_value or [],
        "suggested_values": proposed_value or [],
        "detected_lot": detected_lot,
        "lot_matches_case": (str(detected_lot).upper() == case.lot.upper()) if detected_lot else None,
        "detected_run_ids": proposed_value if record_type in {"mixer", "dispatch"} else [],
        "detected_shifts": proposed_value if record_type == "shift" else [],
        "detected_quantity": parsed.get("detected_quantity"),
        "confidence": confidence,
        "fields": fields,
        "raw_transcript": transcript[:1200],
        "raw_excerpt": transcript[:400],
        "warnings": warnings,
    }


def parse_paperwork(case: Case, *, filename: str = "", raw_bytes: bytes = b"", text_override: str = "") -> dict:
    return _vision_extract_gemini(case, filename=filename, raw_bytes=raw_bytes, text_override=text_override)


def build_sample_pdf(case: Case, run_id: str | None = None) -> bytes:
    """Create a valid minimal PDF representing a recovered factory mixer sheet."""
    target_run = run_id or (case.runs[1].id if len(case.runs) > 1 else case.runs[0].id)
    run_obj = next((r for r in case.runs if r.id == target_run), case.runs[0])
    lines = [
        f"FACTORY MIXER LOG - {case.factory or 'PRODUCTION FLOOR'}",
        f"INGREDIENT: {case.ingredient} | BATCH LOT: {case.lot}",
        f"MIXER UNIT: {run_obj.mixer_id or 'MX-2'} | SHIFT: {run_obj.shift}",
        f"CONFIRMED RUN ID: {run_obj.id} | FINISHED LOT: {run_obj.lot}",
        f"QUANTITY USED: {case.consumed_grams or 1000} g",
        "OPERATOR NOTE: Paper log recovered from cold-room binder.",
    ]
    stream_cmds = ["BT", "/F1 12 Tf", "50 740 Td", "18 TL"]
    for i, line in enumerate(lines):
        esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if i == 0:
            stream_cmds.append(f"({esc}) Tj")
        else:
            stream_cmds.append(f"T* ({esc}) Tj")
    stream_cmds.append("ET")
    stream = "\n".join(stream_cmds).encode("latin-1", errors="replace")

    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        b"4 0 obj\n<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(pdf))
        pdf.extend(obj)
    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode())
    pdf.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return bytes(pdf)
