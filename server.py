import csv
import io
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from flask import Flask, Request, Response, abort, g, request, send_from_directory
from dotenv import load_dotenv
from pydantic import ValidationError
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.exceptions import HTTPException

from recall.auth import SupabaseAuth
from recall.benchmark import generate_adversarial_trial, run_benchmark
from recall.models import Case, Evidence, Revision
from recall.notice import build_recall_notice
from recall.paperwork import build_sample_pdf, parse_paperwork
from recall.scenarios import get_scenario, list_scenarios
from recall.solver import Conflict, SearchLimit, analyze, analyze_timed
from recall.storage import LocalStore, SupabaseStore
from recall.vision import ScanError, scan


def active_entries(events):
    entries = []
    for event in events:
        if event["action"] == "undo":
            entries.pop()
        else:
            entries.append(Evidence.model_validate(event["entry"]))
    return entries


def snapshot(case_id, case, events, result):
    return {
        "id": case_id,
        "revision": len(events),
        "case": case.model_dump(),
        "events": events,
        "evidence": [e.model_dump() for e in active_entries(events)],
        "result": result,
    }


def csv_cell(value):
    text = str(value or "")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def distribution_csv(case, result):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Ingredient", "Ingredient lot", "Shipment", "Source runs", "Finished lots",
        "Destination", "Recipient", "Address", "Phone", "Packets", "Exposure",
    ])
    lots = {run.id: run.lot for run in case.runs}
    for row in result["distribution"]:
        origins = row["possible_origins"]
        values = [
            case.ingredient, case.lot, row["id"], " | ".join(origins),
            " | ".join(sorted({lots[origin] for origin in origins})),
            row["destination"], row["recipient"], row["address"], row["phone"],
            row["packets"], row["exposure"],
        ]
        writer.writerow([csv_cell(value) for value in values])
    return output.getvalue()


class RecallRequest(Request):
    @property
    def max_content_length(self):
        if self.endpoint == "scan_record":
            return 6 * 1024 * 1024
        return super().max_content_length


def _parse_stateless_payload(payload: dict):
    if not isinstance(payload, dict):
        abort(400, "JSON object required")
    if "case" in payload:
        case = Case.model_validate(payload["case"])
        raw_evidence = payload.get("evidence", [])
        evidence = [
            Evidence.model_validate({"revision": idx, **item}) if "revision" not in item else Evidence.model_validate(item)
            for idx, item in enumerate(raw_evidence)
        ]
        offset = int(payload.get("offset", 0) or 0)
        rank_by = payload.get("rank_by")
    else:
        case = Case.model_validate(payload)
        evidence = []
        offset = 0
        rank_by = None
    return case, evidence, offset, rank_by


def create_app(database=None, *, store=None, auth=None):
    app = Flask(__name__, static_folder=None)
    app.request_class = RecallRequest
    receipts = URLSafeTimedSerializer(os.getenv("RECALL_SIGNING_KEY") or secrets.token_hex(32))
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
    if store is None:
        if database is None and os.getenv("SUPABASE_DB_URL"):
            auth = SupabaseAuth.configured()
            store = SupabaseStore(os.environ["SUPABASE_DB_URL"])
        else:
            store = LocalStore(Path(database or Path(app.instance_path) / "recall.sqlite3"))
    if isinstance(store, SupabaseStore) and not auth:
        raise ValueError("Supabase storage requires authenticated access")

    @app.before_request
    def identify_owner():
        if request.path.startswith("/api/cases"):
            g.owner = auth.owner() if auth else None

    @app.after_request
    def protect_responses(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/config")
    def config():
        return {"supabase": {"url": auth.url, "key": auth.key} if auth else None}

    @app.get("/api/scenarios")
    def scenarios():
        return {"scenarios": list_scenarios()}

    @app.errorhandler(ValidationError)
    def invalid_input(error):
        return {
            "error": "Invalid request",
            "details": error.errors(include_input=False, include_context=False, include_url=False),
        }, 422

    @app.errorhandler(Conflict)
    def conflict(error):
        return {"error": str(error)}, 409

    @app.errorhandler(SearchLimit)
    def incomplete(error):
        return {"error": str(error), "code": "search_limit"}, 422

    @app.errorhandler(ScanError)
    def invalid_image(error):
        return {"error": str(error)}, 422

    @app.errorhandler(HTTPException)
    def http_error(error):
        return {"error": error.description}, error.code

    @app.get("/")
    @app.get("/<name>")
    def frontend(name="index.html"):
        if name not in {"index.html", "style.css", "app.js", "solver.js", "atlas.js"}:
            return {"error": "Not found"}, 404
        return send_from_directory(app.root_path, name, max_age=0)

    @app.get("/assets/<name>")
    def asset(name):
        if name not in {"geography.js", "manrope.woff2", "ibmplexmono.woff2",
                        "manrope-OFL.txt", "ibmplexmono-OFL.txt"}:
            abort(404)
        return send_from_directory(Path(app.root_path) / "assets", name)

    @app.get("/examples/<name>")
    def example(name):
        if name not in {"ambiguous-dispatch.json", "mixer.jpg", "D1.jpg", "D3.jpg", "shift.jpg", "other.jpg"}:
            abort(404)
        folder = "examples" if name.endswith(".json") else "examples/records"
        return send_from_directory(Path(app.root_path) / folder, name)

    def load(case_id):
        saved = store.load(g.owner, case_id)
        if saved is None:
            abort(404, "Unknown investigation")
        return saved

    @app.post("/api/cases")
    def create():
        case = Case.model_validate(request.get_json())
        result = analyze(case, [])
        case_id = uuid4().hex
        store.create(g.owner, case_id, case)
        return snapshot(case_id, case, [], result), 201

    @app.get("/api/cases")
    def list_cases():
        cases = []
        for case_id, case, revision, created_at in store.list_cases(g.owner):
            cases.append({
                "id": case_id, "ingredient": case.ingredient, "lot": case.lot,
                "revision": revision, "created_at": created_at,
            })
        return {"cases": cases}

    @app.get("/api/cases/<case_id>")
    def get_case(case_id):
        case, events = load(case_id)
        offset = request.args.get("offset", 0, type=int)
        rank_by = request.args.get("rank_by")
        return snapshot(case_id, case, events, analyze(case, active_entries(events), offset, rank_by=rank_by))

    def update(case_id, change, action, preview=False, rank_by=None, receipt=None):
        case, events = load(case_id)
        if change.revision != len(events):
            raise Conflict("This case changed. Reload it before submitting evidence.")
        event = {"action": action, "time": datetime.now(timezone.utc).isoformat()}
        if action == "apply":
            event["entry"] = change.model_dump()
            if receipt:
                try:
                    proof = receipts.loads(receipt, max_age=900)
                except BadSignature as exc:
                    raise Conflict("The scan has expired or changed. Scan the record again.") from exc
                if proof["case"] != case_id or proof["entry"] != event["entry"]:
                    raise Conflict("The record differs from the scan. Scan it again or choose manual entry.")
                event["source"] = proof["source"]
        elif not active_entries(events):
            raise Conflict("No evidence to undo")
        events.append(event)
        result = analyze(case, active_entries(events), rank_by=rank_by)
        if preview:
            return {"revision": change.revision, "result": result}
        store.append(g.owner, case_id, events)
        return snapshot(case_id, case, events, result)

    @app.post("/api/cases/<case_id>/scan")
    def scan_record(case_id):
        case, events = load(case_id)
        revision = request.form.get("revision", type=int)
        record = request.form.get("record")
        if revision != len(events):
            raise Conflict("This case changed. Reload it before scanning.")
        if record not in {r["record"] for r in analyze(case, active_entries(events))["ranking"]}:
            raise Conflict("Select a missing record first.")
        image = request.files.get("image")
        if not image:
            raise ScanError("Select an image to scan.")
        result = scan(case, record, image.read())
        entry = Evidence(revision=revision, record=record, values=result["values"])
        preview = update(case_id, entry, "apply", preview=True)
        source = {"engine": result["engine"], "sha256": result["sha256"],
                  "fields": [line["text"] for line in result["lines"] if line.get("matched")]}
        receipt = receipts.dumps({"case": case_id, "entry": entry.model_dump(), "source": source})
        return {**result, "receipt": receipt, "preview": preview["result"]}

    @app.post("/api/cases/<case_id>/preview")
    def preview(case_id):
        rank_by = request.args.get("rank_by")
        return update(case_id, Evidence.model_validate(request.get_json()), "apply", preview=True, rank_by=rank_by)

    @app.post("/api/cases/<case_id>/evidence")
    def apply(case_id):
        payload = request.get_json()
        receipt = payload.pop("receipt", None) if isinstance(payload, dict) else None
        if receipt is not None and not isinstance(receipt, str):
            raise ScanError("Invalid scan receipt")
        return update(case_id, Evidence.model_validate(payload), "apply",
                      rank_by=request.args.get("rank_by"), receipt=receipt)

    @app.post("/api/cases/<case_id>/undo")
    def undo(case_id):
        rank_by = request.args.get("rank_by")
        return update(case_id, Revision.model_validate(request.get_json()), "undo", rank_by=rank_by)

    @app.get("/api/cases/<case_id>/distribution.csv")
    def export(case_id):
        case, events = load(case_id)
        result = analyze(case, active_entries(events))
        return Response(
            "\ufeff" + distribution_csv(case, result),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=recall-lens-distribution.csv"},
        )

    @app.get("/api/cases/<case_id>/notice")
    def case_notice(case_id):
        case, events = load(case_id)
        result = analyze(case, active_entries(events))
        return build_recall_notice(case, result)

    @app.post("/api/cases/<case_id>/paperwork")
    def case_paperwork(case_id):
        case, _ = load(case_id)
        return _handle_paperwork(case)

    @app.post("/api/analyze")
    def stateless_analyze():
        case, evidence, offset, rank_by = _parse_stateless_payload(request.get_json())
        result, solve_ms = analyze_timed(case, evidence, offset=offset, rank_by=rank_by)
        return {"case": case.model_dump(), "result": result, "solve_time_ms": solve_ms}

    @app.post("/api/reveal")
    def reveal():
        payload = request.get_json()
        if not isinstance(payload, dict):
            abort(400, "JSON object required")
        rank_by = payload.get("rank_by")
        if "case_id" in payload:
            g.owner = auth.owner() if auth else None
            entry = Evidence.model_validate({
                "revision": payload.get("revision"),
                "record": payload.get("record"),
                "values": payload.get("values"),
            })
            updated = update(payload["case_id"], entry, "apply", rank_by=rank_by)
            return updated
        if "case" not in payload:
            abort(400, "Provide case_id or case")
        case = Case.model_validate(payload["case"])
        raw_evidence = payload.get("evidence", [])
        evidence = [
            Evidence.model_validate({"revision": idx, **item}) if "revision" not in item else Evidence.model_validate(item)
            for idx, item in enumerate(raw_evidence)
        ]
        new_entry = Evidence.model_validate({
            "revision": len(evidence),
            "record": payload.get("record"),
            "values": payload.get("values"),
        })
        next_evidence = [*evidence, new_entry]
        result, solve_ms = analyze_timed(case, next_evidence, rank_by=rank_by)
        return {
            "case": case.model_dump(),
            "evidence": [e.model_dump() for e in next_evidence],
            "result": result,
            "solve_time_ms": solve_ms,
        }

    @app.post("/api/notice")
    def notice():
        case, evidence, offset, rank_by = _parse_stateless_payload(request.get_json())
        result = analyze(case, evidence, offset=offset, rank_by=rank_by)
        return build_recall_notice(case, result)

    @app.post("/api/benchmark")
    def benchmark():
        payload = request.get_json(silent=True) or {}
        trials = int(payload.get("trials", 50))
        seed = int(payload.get("seed", 42))
        return run_benchmark(trials=trials, seed=seed)

    @app.post("/api/adversarial/start")
    def adversarial_start():
        payload = request.get_json(silent=True) or {}
        if "scenario_id" in payload:
            scenario = get_scenario(payload["scenario_id"])
            if not scenario:
                abort(404, "Unknown scenario")
            case = Case.model_validate(scenario["case"])
        elif "case" in payload:
            case = Case.model_validate(payload["case"])
        else:
            abort(400, "Provide scenario_id or case")
        seed = payload.get("seed")
        if seed is not None:
            seed = int(seed)
        result, solve_ms = analyze_timed(case, [])
        trial = generate_adversarial_trial(case, seed=seed)
        return {
            "case": case.model_dump(),
            "result": result,
            "solve_time_ms": solve_ms,
            "adversarial": trial,
        }

    @app.post("/api/paperwork/extract")
    def paperwork_extract():
        if request.content_type and "multipart/form-data" in request.content_type:
            case_raw = request.form.get("case")
            if not case_raw:
                abort(400, "Missing case JSON in form data")
            case = Case.model_validate_json(case_raw)
            return _handle_paperwork(case)
        payload = request.get_json() or {}
        if "case" not in payload:
            abort(400, "Missing case payload")
        case = Case.model_validate(payload["case"])
        sample_kind = payload.get("sample")
        if sample_kind == "mixer_pdf":
            pdf_bytes = build_sample_pdf(case, payload.get("run_id"))
            return parse_paperwork(case, filename=f"mixer-sheet-{case.lot}.pdf", raw_bytes=pdf_bytes)
        if sample_kind == "shift_scan":
            target_shift = case.runs[0].shift
            sample_text = (
                f"SUPERVISOR SHIFT HANDOVER LOG\n"
                f"INGREDIENT: {case.ingredient} | LOT: {case.lot}\n"
                f"SHIFT: {target_shift}\n"
                f"STATUS: Verified on floor register"
            )
            return parse_paperwork(case, filename=f"shift-register-{case.lot}.txt", text_override=sample_text)
        return parse_paperwork(
            case,
            filename=payload.get("filename", "scan.txt"),
            text_override=payload.get("text", ""),
        )

    def _handle_paperwork(case: Case):
        if request.content_type and "multipart/form-data" in request.content_type:
            uploaded = request.files.get("file")
            text_override = request.form.get("text_override", "")
            if uploaded:
                raw = uploaded.read()
                return parse_paperwork(case, filename=uploaded.filename or "upload", raw_bytes=raw, text_override=text_override)
            return parse_paperwork(case, filename="manual-note.txt", text_override=text_override)
        payload = request.get_json() or {}
        if payload.get("sample") == "mixer_pdf":
            pdf_bytes = build_sample_pdf(case, payload.get("run_id"))
            return parse_paperwork(case, filename=f"mixer-sheet-{case.lot}.pdf", raw_bytes=pdf_bytes)
        return parse_paperwork(
            case,
            filename=payload.get("filename", "scan.txt"),
            text_override=payload.get("text", ""),
        )

    return app


if __name__ == "__main__":
    load_dotenv(Path(__file__).with_name(".env"), interpolate=False)
    create_app().run(host="127.0.0.1", port=5000)
