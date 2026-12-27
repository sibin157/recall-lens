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
from recall.models import Case, Evidence, Revision
from recall.solver import Conflict, SearchLimit, analyze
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
        "id": case_id, "revision": len(events), "case": case.model_dump(),
        "events": events, "evidence": [e.model_dump() for e in active_entries(events)],
        "result": result,
    }


def csv_cell(value):
    text = str(value or "")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def distribution_csv(case, result):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Ingredient", "Ingredient lot", "Shipment", "Source runs", "Finished lots",
                     "Destination", "Recipient", "Address", "Phone", "Packets", "Exposure"])
    lots = {run.id: run.lot for run in case.runs}
    for row in result["distribution"]:
        origins = row["possible_origins"]
        values = [case.ingredient, case.lot, row["id"], " | ".join(origins),
                  " | ".join(sorted({lots[origin] for origin in origins})),
                  row["destination"], row["recipient"], row["address"], row["phone"],
                  row["packets"], row["exposure"]]
        writer.writerow([csv_cell(value) for value in values])
    return output.getvalue()


class RecallRequest(Request):
    @property
    def max_content_length(self):
        if self.endpoint == "scan_record":
            return 6 * 1024 * 1024
        return super().max_content_length


def create_app(database=None, *, store=None, auth=None):
    app = Flask(__name__, static_folder=None)
    app.request_class = RecallRequest
    app.config["MAX_CONTENT_LENGTH"] = 128 * 1024
    receipts = URLSafeTimedSerializer(os.getenv("RECALL_SIGNING_KEY") or secrets.token_hex(32))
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
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/config")
    def config():
        return {"supabase": {"url": auth.url, "key": auth.key} if auth else None}

    @app.errorhandler(ValidationError)
    def invalid_input(error):
        return {"error": "Invalid request", "details": error.errors(
            include_input=False, include_context=False, include_url=False)}, 422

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
        if name not in {"index.html", "style.css", "app.js", "solver.js"}:
            return {"error": "Not found"}, 404
        return send_from_directory(app.root_path, name)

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
            cases.append({"id": case_id, "ingredient": case.ingredient, "lot": case.lot,
                          "revision": revision, "created_at": created_at})
        return {"cases": cases}

    @app.get("/api/cases/<case_id>")
    def get_case(case_id):
        case, events = load(case_id)
        offset = request.args.get("offset", 0, type=int)
        return snapshot(case_id, case, events, analyze(case, active_entries(events), offset))

    def update(case_id, change, action, preview=False, receipt=None):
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
        result = analyze(case, active_entries(events))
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
        return update(case_id, Evidence.model_validate(request.get_json()), "apply", preview=True)

    @app.post("/api/cases/<case_id>/evidence")
    def apply(case_id):
        payload = request.get_json()
        receipt = payload.pop("receipt", None) if isinstance(payload, dict) else None
        if receipt is not None and not isinstance(receipt, str):
            raise ScanError("Invalid scan receipt")
        return update(case_id, Evidence.model_validate(payload), "apply", receipt=receipt)

    @app.post("/api/cases/<case_id>/undo")
    def undo(case_id):
        return update(case_id, Revision.model_validate(request.get_json()), "undo")

    @app.get("/api/cases/<case_id>/distribution.csv")
    def export(case_id):
        case, events = load(case_id)
        result = analyze(case, active_entries(events))
        return Response("\ufeff" + distribution_csv(case, result), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=recall-lens-distribution.csv"})

    return app


if __name__ == "__main__":
    load_dotenv(Path(__file__).with_name(".env"), interpolate=False)
    create_app().run(host="127.0.0.1", port=5000)
