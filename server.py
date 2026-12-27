import csv
import io
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from flask import Flask, Response, abort, g, request, send_from_directory
from dotenv import load_dotenv
from pydantic import ValidationError
from werkzeug.exceptions import HTTPException

from recall.auth import SupabaseAuth
from recall.models import Case, Evidence, Revision
from recall.solver import Conflict, SearchLimit, analyze
from recall.storage import LocalStore, SupabaseStore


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


def create_app(database=None, *, store=None, auth=None):
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 128 * 1024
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

    @app.errorhandler(HTTPException)
    def http_error(error):
        return {"error": error.description}, error.code

    @app.get("/")
    @app.get("/<name>")
    def frontend(name="index.html"):
        if name not in {"index.html", "style.css", "app.js", "solver.js"}:
            return {"error": "Not found"}, 404
        return send_from_directory(app.root_path, name)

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

    def update(case_id, change, action, preview=False):
        case, events = load(case_id)
        if change.revision != len(events):
            raise Conflict("This case changed. Reload it before submitting evidence.")
        event = {"action": action, "time": datetime.now(timezone.utc).isoformat()}
        if action == "apply":
            event["entry"] = change.model_dump()
        elif not active_entries(events):
            raise Conflict("No evidence to undo")
        events.append(event)
        result = analyze(case, active_entries(events))
        if preview:
            return {"revision": change.revision, "result": result}
        store.append(g.owner, case_id, events)
        return snapshot(case_id, case, events, result)

    @app.post("/api/cases/<case_id>/preview")
    def preview(case_id):
        return update(case_id, Evidence.model_validate(request.get_json()), "apply", preview=True)

    @app.post("/api/cases/<case_id>/evidence")
    def apply(case_id):
        return update(case_id, Evidence.model_validate(request.get_json()), "apply")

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
