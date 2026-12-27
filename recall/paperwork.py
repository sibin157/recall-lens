import re
import struct
import zlib

from .models import Case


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
        # Look for text inside PDF (...) Tj / [...] TJ operators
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


def extract_text_from_upload(filename: str, content: bytes) -> tuple[str, str]:
    lower = (filename or "").lower()
    if lower.endswith(".pdf") or content.startswith(b"%PDF"):
        return _extract_pdf_text(content), "pdf"
    if lower.endswith(".png") or content.startswith(b"\x89PNG"):
        return _extract_png_text(content), "image"
    if lower.endswith((".jpg", ".jpeg", ".webp", ".gif")):
        # Try any ASCII OCR comments/XMP embedded in image metadata
        ascii_notes = re.findall(rb"[A-Za-z0-9:,\.\-\s]{8,}", content)
        snippet = " ".join(x.decode("ascii", errors="ignore") for x in ascii_notes[:25])
        return snippet if any(k in snippet.lower() for k in ("lot", "run", "shift", "mixer")) else "", "image"
    return content.decode("utf-8", errors="replace"), "text"


def parse_paperwork(case: Case, *, filename: str = "", raw_bytes: bytes = b"", text_override: str = "") -> dict:
    extracted_text, source_kind = (
        (text_override, "text") if text_override.strip() else extract_text_from_upload(filename, raw_bytes)
    )
    cleaned = re.sub(r"\s+", " ", extracted_text).strip()
    upper = cleaned.upper()

    # 1. Detect ingredient lot / batch ID
    lot_match = re.search(
        r"(?:INGREDIENT\s+LOT|BATCH\s+LOT|BATCH|LOT)\s*[:#\-]?\s*([A-Z0-9\-]{2,20})",
        upper,
    )
    detected_lot = lot_match.group(1) if lot_match else (case.lot if case.lot.upper() in upper else None)

    # 2. Detect Run IDs (e.g. R1, R 2 -> R2) and Shift names
    run_ids_found: list[str] = []
    for run in case.runs:
        pat = re.escape(run.id.upper()).replace(r"\ ", r"\s*")
        # Allow optional whitespace between prefix and digit for messy OCR like "R 2"
        relaxed = re.sub(r"([A-Z]+)(\d+)", r"\1\\s*\2", run.id.upper())
        if re.search(rf"(?<![A-Z0-9])(?:{pat}|{relaxed})(?![A-Z0-9])", upper):
            run_ids_found.append(run.id)

    shifts_found: list[str] = []
    seen_shifts = []
    for run in case.runs:
        if run.shift not in seen_shifts:
            seen_shifts.append(run.shift)
    for shift_name in seen_shifts:
        if re.search(rf"\b{re.escape(shift_name.upper())}\b", upper):
            shifts_found.append(shift_name)

    shipments_found: list[str] = []
    for s in case.shipments:
        if s.candidates and len(s.candidates) > 1 and re.search(rf"\b{re.escape(s.id.upper())}\b", upper):
            shipments_found.append(s.id)

    # 3. Detect quantity (grams / kg / packets)
    qty_match = re.search(r"(\d+(?:\.\d+)?)\s*(KG|GRAMS|GRAM|G|PACKETS|PKTS)\b", upper)
    detected_quantity = f"{qty_match.group(1)} {qty_match.group(2).lower()}" if qty_match else None

    # 4. Classify record_type and proposed values
    has_dispatch_kw = any(k in upper for k in ("DISPATCH", "GATE PASS", "CHALLAN", "SHIPMENT"))
    has_mixer_kw = any(k in upper for k in ("MIXER", "BLENDER", "BATCH SHEET", "KETTLE", "PRESS"))
    has_shift_kw = any(k in upper for k in ("SHIFT", "SUPERVISOR", "HANDOVER", "ROSTER"))

    if (has_dispatch_kw or shipments_found) and shipments_found and run_ids_found:
        record_type = f"dispatch:{shipments_found[0]}"
        suggested_values = [run_ids_found[0]]
    elif has_mixer_kw or (run_ids_found and not has_shift_kw):
        record_type = "mixer"
        suggested_values = run_ids_found
    elif has_shift_kw or shifts_found:
        record_type = "shift"
        suggested_values = shifts_found
    else:
        record_type = "mixer"
        suggested_values = run_ids_found or shifts_found

    if suggested_values and detected_lot == case.lot.upper():
        confidence = "high"
    elif suggested_values:
        confidence = "medium"
    else:
        confidence = "manual_review"

    return {
        "filename": filename or "uploaded-paperwork",
        "source_kind": source_kind,
        "requires_human_verification": True,
        "needs_manual_transcription": source_kind == "image" and not cleaned,
        "record_type": record_type,
        "suggested_values": suggested_values,
        "detected_lot": detected_lot,
        "lot_matches_case": (detected_lot or "").upper() == case.lot.upper() if detected_lot else None,
        "detected_run_ids": run_ids_found,
        "detected_shifts": shifts_found,
        "detected_quantity": detected_quantity,
        "confidence": confidence,
        "raw_excerpt": cleaned[:400],
    }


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
