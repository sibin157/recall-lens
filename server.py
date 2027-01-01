import csv
import hashlib
import io
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv
from flask import Flask, Request, Response, abort, g, request, send_from_directory, session
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import ValidationError
from werkzeug.exceptions import HTTPException

from recall.auth import SupabaseAuth
from recall.benchmark import generate_adversarial_trial, run_benchmark
from recall.models import Case, Evidence, Revision
from recall.notice import build_recall_notice
from recall.paperwork import build_sample_pdf, parse_paperwork
from recall.scenarios import get_scenario, list_scenarios
from recall.solver import Conflict, SearchLimit, analyze, analyze_timed, diagnose_conflict_mus
from recall.storage import LocalStore, SupabaseStore
from recall.vision import ScanError, scan


class RecallRequest(Request):
    max_form_memory_size = 5 * 1024 * 1024


def active_entries(events):
    entries = []
    for event in events:
        if event["action"] == "undo":
            entries.pop()
        else:
            entries.append(Evidence.model_validate(event["entry"]))
    return entries


def _share_code_for_case_id(case_id: str) -> str:
    return "RL-" + hashlib.sha256(("recalllens:" + case_id).encode()).hexdigest()[:8].upper()


def snapshot(case_id, case, events, result):
    return {
        "id": case_id,
        "share_code": _share_code_for_case_id(case_id),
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
        staff_count = int(payload.get("staff_count", 1) or 1)
    else:
        case = Case.model_validate(payload)
        evidence = []
        offset = 0
        rank_by = None
        staff_count = 1
    if staff_count < 1 or staff_count > 3:
        abort(422, "staff_count must be between 1 and 3")
    return case, evidence, offset, rank_by, staff_count


def _build_public_snapshot(share_code: str, case: Case, result: dict) -> dict:
    """Build a strictly sanitized public verification record without recipient PII."""
    lots_by_run = {r.id: r.lot for r in case.runs}
    updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    verdicts = {}

    for row in result.get("distribution", []):
        origins = row.get("possible_origins", [])
        finished_lots = sorted({lots_by_run[rid] for rid in origins if rid in lots_by_run})
        if row["exposure"] == "confirmed":
            status = "QUARANTINE_NOW"
            status_label = "QUARANTINE IMMEDIATELY"
            action = (
                f"Confirmed contaminated batch reach via {', '.join(origins)}. "
                "Stop sales immediately, isolate stock, and label DO NOT SELL."
            )
        else:
            status = "HOLD_VERIFY"
            status_label = "HOLD & VERIFY"
            action = (
                "Potentially affected under incomplete factory records (Zero-False-Negative safeguard). "
                "Hold stock off retail shelves until further clearance."
            )
        verdicts[row["id"]] = {
            "shipment_id": row["id"],
            "destination_city": row["destination"],
            "packets": row["packets"],
            "finished_lots": finished_lots,
            "status": status,
            "status_label": status_label,
            "action_instruction": action,
            "zero_fn_verified": False,
        }

    for row in result.get("cleared_shipments", []):
        cands = row.get("candidates") or [r.id for r in case.runs]
        finished_lots = sorted({lots_by_run[rid] for rid in cands if rid in lots_by_run})
        verdicts[row["id"]] = {
            "shipment_id": row["id"],
            "destination_city": row["destination"],
            "packets": row["packets"],
            "finished_lots": finished_lots,
            "status": "CLEARED_SAFE",
            "status_label": "CLEARED SAFE",
            "action_instruction": (
                "Mathematically proven unreachable from any valid contamination history (OR-Tools CP-SAT INFEASIBLE). "
                "Safe to retain on retail shelves."
            ),
            "zero_fn_verified": True,
        }

    return {
        "share_code": share_code,
        "scenario_id": case.scenario_id,
        "ingredient": case.ingredient,
        "source_lot": case.lot,
        "factory": case.factory or "Manufacturing Unit",
        "updated_at": updated_at,
        "packets_in_scope": result.get("packets_in_scope"),
        "packets_spared": result.get("packets_spared"),
        "verdicts": verdicts,
    }


def create_app(database=None, *, store=None, auth=None):
    app = Flask(__name__, static_folder=None)
    app.request_class = RecallRequest
    receipts = URLSafeTimedSerializer(os.getenv("RECALL_SIGNING_KEY") or secrets.token_hex(32))
    app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
    if store is None:
        if database is None and os.getenv("SUPABASE_DB_URL"):
            auth = SupabaseAuth.configured()
            store = SupabaseStore(os.environ["SUPABASE_DB_URL"])
        else:
            store = LocalStore(Path(database or Path(app.instance_path) / "recall.sqlite3"))
    if isinstance(store, SupabaseStore) and not auth:
        raise ValueError("Supabase storage requires authenticated access")
    hosted_demo = os.getenv("RECALL_DEMO") == "1" and not auth
    if hosted_demo:
        app.config.update(SECRET_KEY=secrets.token_hex(32), SESSION_COOKIE_SECURE=True,
                          SESSION_COOKIE_SAMESITE="Lax")

    public_snapshots: dict[str, dict] = {}
    for sc in list_scenarios():
        sc_case = Case.model_validate(sc["case"])
        sc_res = analyze(sc_case, [])
        sc_code = "SC-" + sc["id"].upper()
        snap = _build_public_snapshot(sc_code, sc_case, sc_res)
        public_snapshots[sc_code] = snap
        public_snapshots[sc["id"]] = snap

    def register_public_snapshot(share_code: str, case: Case, result: dict):
        if hosted_demo and request.path in ("/api/analyze", "/api/reveal", "/api/notice"):
            return
        snap = _build_public_snapshot(share_code, case, result)
        public_snapshots[share_code] = snap
        if case.scenario_id and not hosted_demo:
            public_snapshots[case.scenario_id] = snap
        return snap

    def case_owner():
        if hosted_demo:
            return session.setdefault("owner", uuid4().hex)
        identity = auth.owner() if auth else None
        # Local workspaces can require sign-in while retaining a shared case library.
        return None if isinstance(store, LocalStore) else identity

    @app.before_request
    def identify_owner():
        if request.path.startswith("/api/cases"):
            g.owner = case_owner()

    @app.after_request
    def protect_responses(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/config")
    def config():
        return {"supabase": {"url": auth.url, "key": auth.key} if auth else None, "demo": hosted_demo}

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
        body = {"error": str(error)}
        if getattr(error, "diagnosis", None):
            body["conflict_diagnosis"] = error.diagnosis
        return body, 409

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
        if name not in {"index.html", "style.css", "app.js", "solver.js", "atlas.js", "check.html"}:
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
        return send_from_directory(Path(app.root_path) / folder, name, max_age=0)

    @app.get("/check")
    def check_page():
        return send_from_directory(app.root_path, "check.html", max_age=0)

    @app.get("/api/check")
    def public_check():
        code = (request.args.get("code") or request.args.get("scenario") or "").strip()
        lot = (request.args.get("lot") or request.args.get("shipment_id") or "").strip()
        if not code:
            abort(400, "Provide code or scenario query parameter")
        snap = public_snapshots.get(code)
        if snap is None and not auth and not hosted_demo:
            for case_id, case, _, _ in store.list_cases(None):
                if _share_code_for_case_id(case_id) == code:
                    _, events = store.load(None, case_id)
                    snap = register_public_snapshot(code, case, analyze(case, active_entries(events)))
                    break
        if snap is None:
            abort(404, "Unknown recall verification code")

        verdicts_dict = snap["verdicts"]
        if lot:
            match = verdicts_dict.get(lot)
            if not match:
                lot_u = lot.upper()
                match = next(
                    (v for v in verdicts_dict.values() if any(fl.upper() == lot_u for fl in v["finished_lots"])),
                    None,
                )
            if not match:
                abort(404, f"Batch or shipment '{lot}' not found under recall code {snap['share_code']}")
            return {
                "share_code": snap["share_code"],
                "ingredient": snap["ingredient"],
                "source_lot": snap["source_lot"],
                "factory": snap["factory"],
                "updated_at": snap["updated_at"],
                "verdict": match,
                "all_shipments": list(verdicts_dict.values()),
            }

        return {
            "share_code": snap["share_code"],
            "ingredient": snap["ingredient"],
            "source_lot": snap["source_lot"],
            "factory": snap["factory"],
            "updated_at": snap["updated_at"],
            "packets_in_scope": snap["packets_in_scope"],
            "packets_spared": snap["packets_spared"],
            "all_shipments": list(verdicts_dict.values()),
        }

    def load(case_id):
        saved = store.load(g.owner, case_id)
        if saved is None:
            abort(404, "Unknown investigation")
        return saved

    def _staff_arg():
        val = request.args.get("staff_count", 1, type=int)
        if val < 1 or val > 3:
            abort(422, "staff_count must be between 1 and 3")
        return val

    @app.post("/api/cases")
    def create():
        case = Case.model_validate(request.get_json())
        result = analyze(case, [], staff_count=_staff_arg())
        case_id = uuid4().hex
        store.create(g.owner, case_id, case)
        register_public_snapshot(_share_code_for_case_id(case_id), case, result)
        return snapshot(case_id, case, [], result), 201

    @app.get("/api/cases")
    def list_cases():
        cases = []
        for case_id, case, revision, created_at in store.list_cases(g.owner):
            cases.append({
                "id": case_id,
                "share_code": _share_code_for_case_id(case_id),
                "ingredient": case.ingredient,
                "lot": case.lot,
                "revision": revision,
                "created_at": created_at,
            })
        return {"cases": cases}

    @app.get("/api/cases/<case_id>")
    def get_case(case_id):
        case, events = load(case_id)
        offset = request.args.get("offset", 0, type=int)
        rank_by = request.args.get("rank_by")
        result = analyze(case, active_entries(events), offset, rank_by=rank_by, staff_count=_staff_arg())
        register_public_snapshot(_share_code_for_case_id(case_id), case, result)
        return snapshot(case_id, case, events, result)

    def update(case_id, change, action, preview=False, rank_by=None, staff_count=1, receipt=None):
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
        result = analyze(case, active_entries(events), rank_by=rank_by, staff_count=staff_count)
        if preview:
            return {"revision": change.revision, "result": result}
        store.append(g.owner, case_id, events)
        register_public_snapshot(_share_code_for_case_id(case_id), case, result)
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
        preview_res = update(case_id, entry, "apply", preview=True)
        source = {
            "engine": result["engine"],
            "sha256": result["sha256"],
            "fields": [line["text"] for line in result["lines"] if line.get("matched")],
        }
        receipt = receipts.dumps({"case": case_id, "entry": entry.model_dump(), "source": source})
        return {**result, "receipt": receipt, "preview": preview_res["result"]}

    @app.post("/api/cases/<case_id>/preview")
    def preview(case_id):
        return update(
            case_id, Evidence.model_validate(request.get_json()), "apply",
            preview=True, rank_by=request.args.get("rank_by"), staff_count=_staff_arg(),
        )

    @app.post("/api/cases/<case_id>/evidence")
    def apply(case_id):
        payload = request.get_json()
        receipt = payload.pop("receipt", None) if isinstance(payload, dict) else None
        if receipt is not None and not isinstance(receipt, str):
            raise ScanError("Invalid scan receipt")
        return update(
            case_id, Evidence.model_validate(payload), "apply",
            rank_by=request.args.get("rank_by"), staff_count=_staff_arg(), receipt=receipt,
        )

    @app.post("/api/cases/<case_id>/undo")
    def undo(case_id):
        return update(
            case_id, Revision.model_validate(request.get_json()), "undo",
            rank_by=request.args.get("rank_by"), staff_count=_staff_arg(),
        )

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
        share_code = _share_code_for_case_id(case_id)
        register_public_snapshot(share_code, case, result)
        return build_recall_notice(case, result, share_code=share_code, host_url=request.host_url)

    @app.post("/api/cases/<case_id>/paperwork")
    def case_paperwork(case_id):
        case, _ = load(case_id)
        return _handle_paperwork(case)

    @app.post("/api/analyze")
    def stateless_analyze():
        payload = request.get_json()
        case, evidence, offset, rank_by, staff_count = _parse_stateless_payload(payload)
        result, solve_ms = analyze_timed(case, evidence, offset=offset, rank_by=rank_by, staff_count=staff_count)
        share_code = payload.get("share_code") or (
            "SC-" + case.scenario_id.upper() if case.scenario_id else "RL-" + case.lot.upper()
        )
        register_public_snapshot(share_code, case, result)
        return {"case": case.model_dump(), "result": result, "solve_time_ms": solve_ms, "share_code": share_code}

    @app.post("/api/reveal")
    def reveal():
        payload = request.get_json()
        if not isinstance(payload, dict):
            abort(400, "JSON object required")
        rank_by = payload.get("rank_by")
        staff_count = int(payload.get("staff_count", 1) or 1)
        if staff_count < 1 or staff_count > 3:
            abort(422, "staff_count must be between 1 and 3")
        if "case_id" in payload:
            g.owner = case_owner()
            entry = Evidence.model_validate({
                "revision": payload.get("revision"),
                "record": payload.get("record"),
                "values": payload.get("values"),
            })
            return update(payload["case_id"], entry, "apply", rank_by=rank_by, staff_count=staff_count)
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
        result, solve_ms = analyze_timed(case, next_evidence, rank_by=rank_by, staff_count=staff_count)
        share_code = payload.get("share_code") or (
            "SC-" + case.scenario_id.upper() if case.scenario_id else "RL-" + case.lot.upper()
        )
        register_public_snapshot(share_code, case, result)
        return {
            "case": case.model_dump(),
            "evidence": [e.model_dump() for e in next_evidence],
            "result": result,
            "solve_time_ms": solve_ms,
            "share_code": share_code,
        }

    @app.post("/api/diagnose")
    def diagnose():
        payload = request.get_json()
        if not isinstance(payload, dict) or "case" not in payload:
            abort(400, "Provide case and evidence")
        case = Case.model_validate(payload["case"])
        raw_evidence = payload.get("evidence", [])
        evidence = [
            Evidence.model_validate({"revision": idx, **item}) if "revision" not in item else Evidence.model_validate(item)
            for idx, item in enumerate(raw_evidence)
        ]
        prop = None
        if payload.get("proposed_record") is not None:
            pr = payload["proposed_record"]
            prop = Evidence.model_validate({"revision": len(evidence), **pr}) if "revision" not in pr else Evidence.model_validate(pr)
        return diagnose_conflict_mus(case, evidence, proposed_record=prop)

    @app.post("/api/notice")
    def notice():
        payload = request.get_json()
        case, evidence, offset, rank_by, staff_count = _parse_stateless_payload(payload)
        result = analyze(case, evidence, offset=offset, rank_by=rank_by, staff_count=staff_count)
        share_code = (payload.get("share_code") if isinstance(payload, dict) else None) or (
            "SC-" + case.scenario_id.upper() if case.scenario_id else "RL-" + case.lot.upper()
        )
        register_public_snapshot(share_code, case, result)
        return build_recall_notice(case, result, share_code=share_code, host_url=request.host_url)

    @app.post("/api/benchmark")
    def benchmark():
        payload = request.get_json(silent=True) or {}
        trials = int(payload.get("trials", 50))
        seed = int(payload.get("seed", 42))
        include_cip = bool(payload.get("include_cip", False))
        return run_benchmark(trials=trials, seed=seed, include_cip=include_cip)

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
        if sample_kind == "cip_scan" and case.cip_edges:
            e = case.cip_edges[0]
            sample_text = (
                f"CIP CLEANING SENSOR LOG\n"
                f"EQUIPMENT: {e.mixer_id} | EDGE: {e.edge_id} ({e.from_run_id} -> {e.to_run_id})\n"
                f"STATUS: CLEANED VERIFIED\n"
            )
            return parse_paperwork(case, filename=f"cip-log-{e.edge_id}.txt", text_override=sample_text)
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


class _LazyApp:
    def __init__(self):
        self._app = None

    def __call__(self, environ, start_response):
        if self._app is None:
            load_dotenv(Path(__file__).with_name(".env"), interpolate=False)
            self._app = create_app()
        return self._app(environ, start_response)


app = _LazyApp()


if __name__ == "__main__":
    load_dotenv(Path(__file__).with_name(".env"), interpolate=False)
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    create_app().run(host=host, port=port)
