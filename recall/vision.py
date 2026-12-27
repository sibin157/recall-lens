"""Read structured production sheets locally. OCR output is a draft for review."""
import hashlib
import io
import re
from threading import Lock

from PIL import Image, ImageOps, UnidentifiedImageError

from .solver import Conflict


class ScanError(ValueError):
    pass


_reader = None
_lock = Lock()


def read_image(raw):
    try:
        with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as original:
            if original.width * original.height > 16_000_000:
                raise ScanError("Use a photo with at most 16 megapixels.")
            image = ImageOps.exif_transpose(original).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ScanError("Choose a readable JPEG, PNG or WebP image.") from exc
    image.thumbnail((1800, 1800))
    # Load the ONNX models once per process. The pipeline shares mutable state.
    global _reader
    with _lock:
        if _reader is None:
            from rapidocr_onnxruntime import RapidOCR
            _reader = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        data, _ = _reader(image)
    lines = []
    for points, text, score in data or []:
        xs, ys = zip(*points)
        lines.append({
            "text": text.strip(), "score": round(float(score), 3),
            "box": [min(xs) / image.width, min(ys) / image.height,
                    (max(xs) - min(xs)) / image.width, (max(ys) - min(ys)) / image.height],
        })
    return lines


def interpret(case, record, lines):
    """Require an exact document identifier and a unique match for every value."""
    kind, _, shipment = record.partition(":")
    expected = shipment if kind == "dispatch" else case.lot
    identifier = "DISPATCH" if kind == "dispatch" else "LOT"
    field = "SHIFT" if kind == "shift" else "RUN"
    fields = {}
    heading = False
    for line in lines:
        text = line["text"]
        if re.sub(r"\s+", "", text.upper()) == kind.upper() + "LOG":
            heading = True
        match = re.fullmatch(r"(LOT|DISPATCH|RUN|SHIFT)\s*[:：]\s*(.+)", text, re.I)
        if match:
            fields.setdefault(match[1].upper(), []).append((match[2].strip(), line))
    ids = fields.get(identifier, [])
    if any(value.casefold() != expected.casefold() for value, _ in ids):
        raise Conflict(f"The document references a different {identifier.lower()}. Expected {expected}.")
    if not heading or len(ids) != 1 or len(fields.get(field, [])) != 1:
        raise ScanError(f"Check the {kind} log heading and the {identifier} and {field} fields.")
    value, line = fields[field][0]
    if min(ids[0][1]["score"], line["score"]) < 0.85:
        raise ScanError("The identifiers are hard to read. Retake the photo or enter them manually.")
    choices = {r.shift if kind == "shift" else r.id for r in case.runs}
    selected = []
    for item in re.split(r"[,;+]", value):
        matches = [v for v in choices if v.casefold() == item.strip().casefold()]
        if len(matches) != 1 or matches[0] in selected:
            raise ScanError(f"Cannot uniquely match {item} to the case. Review the original.")
        selected.append(matches[0])
    for _, match in (ids[0], fields[field][0]):
        match["matched"] = True
    return selected


def scan(case, record, raw):
    lines = read_image(raw)
    values = interpret(case, record, lines)
    return {
        "values": values, "lines": lines, "engine": "RapidOCR / ONNX",
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
