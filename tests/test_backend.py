import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from recall.auth import SupabaseAuth
from recall.models import Case, Evidence
from recall.paperwork import build_sample_pdf, parse_paperwork
from recall.scenarios import get_scenario
from recall.solver import analyze, diagnose_conflict_mus, verify_shipment_reachability_cpsat
from server import create_app


def example():
    return {
        "ingredient": "Spice mix", "lot": "S17", "affected_count": 1,
        "runs": [{"id": f"R{i}", "lot": f"F{i}", "shift": "AM" if i <= 2 else "PM"}
                 for i in range(1, 5)],
        "shipments": [{"id": f"D{i}", "destination": city, "packets": 2500, "candidates": [f"R{i}"]}
                      for i, city in enumerate(["Kochi", "Chennai", "Bengaluru", "Hyderabad"], 1)],
    }


class SolverTests(unittest.TestCase):
    def test_large_fixed_dispatch_list_reuses_capacity_search(self):
        case = example()
        case["affected_count"] = 8
        case["runs"] = [{"id": f"R{i}", "lot": f"F{i}", "shift": str(i % 2)}
                        for i in range(16)]
        case["shipments"] = [{"id": f"D{i}", "destination": "Kochi", "packets": 100,
                              "candidates": [f"R{i % 16}"]} for i in range(64)]
        result = analyze(Case(**case), [])
        self.assertEqual(result["history_count"], 12870)
        self.assertEqual(result["packets_in_scope"], 6400)
        self.assertEqual(result["ranking"][0]["worst_packets"], 3200)

    def test_adaptive_plan_changes_the_second_record(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "ambiguous-dispatch.json"
        result = analyze(Case.model_validate_json(path.read_text()), [])
        self.assertEqual(result["history_count"], 8)
        self.assertEqual(result["ranking"][0]["worst_packets"], 5000)
        plan = result["two_step_plan"]
        self.assertEqual(plan["worst_packets"], 2500)
        self.assertEqual({b["values"]: b["next_record"] for b in plan["branches"]},
                         {("R1",): "dispatch:D1", ("R3",): "dispatch:D3"})

    def test_guarantees_include_the_union_of_each_outcome(self):
        case = example()
        result = analyze(Case(**case), [])
        self.assertEqual(result["packets_in_scope"], 10000)
        self.assertEqual([r["guaranteed_reduction"] for r in result["ranking"]], [7500, 5000])
        case["affected_count"] = 2
        result = analyze(Case(**case), [])
        self.assertEqual(result["history_count"], 6)
        self.assertEqual([r["guaranteed_reduction"] for r in result["ranking"]], [5000, 0])

    def test_quantity_ranges_and_split_shipments(self):
        case = example()
        del case["affected_count"]
        case["consumed_grams"] = 120
        for run in case["runs"]:
            run.update(min_grams=50, max_grams=70)
        case["runs"][0]["used"] = True
        case["runs"][3]["used"] = False
        case["shipments"].append(dict(id="D5", destination="Pune", packets=500, candidates=["R1"]))
        result = analyze(Case(**case), [])
        self.assertEqual(result["history_count"], 2)
        self.assertEqual(result["packets_in_scope"], 8000)
        self.assertEqual([s["exposure"] for s in result["distribution"]],
                         ["confirmed", "possible", "possible", "confirmed"])
        for witness in result["histories"]:
            self.assertEqual(sum(witness["affected_runs"].values()), 120)

    def test_unreadable_record_loses_its_guarantee(self):
        case = example()
        case["possibly_unreadable"] = ["mixer"]
        result = analyze(Case(**case), [])
        shift, mixer = result["ranking"]
        self.assertEqual(shift["record"], "shift")
        self.assertEqual(mixer["guaranteed_reduction"], 0)
        self.assertIsNone(mixer["outcomes"][0]["values"])

    def test_two_documents_together_resolve_an_ambiguous_dispatch(self):
        case = example()
        case["runs"] = case["runs"][:2]
        case["shipments"] = case["shipments"][:2]
        for run in case["runs"]:
            run["capacity"] = 2500
        for shipment in case["shipments"]:
            del shipment["candidates"]
        result = analyze(Case(**case), [])
        self.assertEqual(result["history_count"], 4)
        self.assertTrue(all(r["guaranteed_reduction"] == 0 for r in result["ranking"]))
        plan = result["two_step_plan"]
        self.assertEqual(plan["worst_packets"], 2500)
        self.assertEqual(plan["first_record"], "mixer")
        self.assertTrue(all(b["next_record"] == "dispatch:D1" for b in plan["branches"]))
        for row in result["distribution"]:
            self.assertIn(row["id"], row["included_witness"]["exposed_shipments"])
            self.assertNotIn(row["id"], row["excluded_witness"]["exposed_shipments"])
        case["runs"][0]["used"] = True
        result = analyze(Case(**case), [])
        self.assertEqual(result["ranking"][0]["record"], "dispatch:D1")
        self.assertEqual(result["ranking"][0]["guaranteed_reduction"], 2500)


class ApiTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "test.sqlite"
        self.client = create_app(self.db).test_client()
        response = self.client.post("/api/cases", json=example())
        self.assertEqual(response.status_code, 201)
        self.url = "/api/cases/" + response.json["id"]

    def test_hosted_demo_isolates_cases_but_shares_batch_checks(self):
        with patch.dict("os.environ", {"RECALL_DEMO": "1"}):
            app = create_app(self.db)
        first, second = app.test_client(), app.test_client()
        case = first.post("/api/cases", json=example()).json
        url = "/api/cases/" + case["id"]
        self.assertEqual(first.get(url).status_code, 200)
        self.assertEqual(second.get("/api/cases").json["cases"], [])
        self.assertEqual(second.get(url).status_code, 404)
        self.assertEqual(second.post("/api/reveal", json={
            "case_id": case["id"], "revision": 0, "record": "mixer", "values": ["R1"]
        }).status_code, 404)
        check = "/api/check?code=" + case["share_code"]
        self.assertEqual(second.get(check).status_code, 200)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_conflict_and_stale_revision_preserve_scope(self):
        url = self.url + "/evidence"
        first = self.client.post(url, json={"revision": 0, "record": "shift", "values": ["AM"]})
        self.assertEqual(first.json["result"]["packets_in_scope"], 5000)
        for revision, run in [(0, "R2"), (1, "R3")]:
            response = self.client.post(url, json={"revision": revision, "record": "mixer", "values": [run]})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.client.get(self.url).json, first.json)
        second = self.client.post(url, json={"revision": 1, "record": "mixer", "values": ["R2"]})
        self.assertEqual(second.json["result"]["packets_in_scope"], 2500)
        restored = create_app(self.db).test_client()
        self.assertEqual(restored.get(self.url).json, second.json)
        rows = list(csv.DictReader(io.StringIO(restored.get(self.url + "/distribution.csv").text.lstrip("\ufeff"))))
        self.assertEqual([r["Destination"] for r in rows], ["Chennai"])
        undone = restored.post(self.url + "/undo", json={"revision": 2}).json
        self.assertEqual(undone["revision"], 3)
        self.assertEqual(undone["result"], first.json["result"])
        self.assertEqual(len(undone["events"]), 3)

    def test_preview_has_no_side_effects(self):
        before = self.client.get(self.url).json
        entry = {"revision": 0, "record": "mixer", "values": ["R2"]}
        preview = self.client.post(self.url + "/preview", json=entry)
        self.assertEqual(preview.json["result"]["packets_in_scope"], 2500)
        self.assertEqual(self.client.get(self.url).json, before)
        saved = self.client.post(self.url + "/evidence", json=entry)
        self.assertEqual(saved.json["result"], preview.json["result"])
        self.assertEqual(self.client.post(self.url + "/preview", json=entry).status_code, 409)

    @patch("recall.auth.requests.get")
    def test_supabase_requires_verified_identity(self, get_user):
        auth = SupabaseAuth("https://example.supabase.co", "sb_publishable_test")
        client = create_app(self.db, auth=auth).test_client()
        self.assertEqual(client.get(self.url).status_code, 401)
        headers = {"Authorization": "Bearer test-token"}
        get_user.return_value.status_code = 401
        self.assertEqual(client.get(self.url, headers=headers).status_code, 401)
        get_user.return_value.status_code = 200
        get_user.return_value.json.return_value = {"id": "invalid"}
        self.assertEqual(client.get(self.url, headers=headers).status_code, 503)
        get_user.return_value.json.return_value = {"id": "a3b40c11-174e-45d3-8c8c-6044bded4611"}
        self.assertEqual(client.get(self.url, headers=headers).status_code, 200)
        self.assertEqual(get_user.call_args.kwargs["headers"]["Authorization"], "Bearer test-token")

    def test_invalid_or_infeasible_input_does_not_create_cases(self):
        for field, value in [("affected_count", True), ("affected_count", 5), ("consumed_grams", 0)]:
            case = example()
            case[field] = value
            self.assertEqual(self.client.post("/api/cases", json=case).status_code, 422)
        case = example()
        case["runs"][0]["capacity"] = 100
        self.assertEqual(self.client.post("/api/cases", json=case).status_code, 409)
        self.assertEqual(len(self.client.get("/api/cases").json["cases"]), 1)

    def test_unreadable_entry_does_not_change_distribution(self):
        response = self.client.post(self.url + "/evidence", json={"revision": 0, "record": "mixer", "values": None})
        self.assertEqual(response.json["result"]["packets_in_scope"], 10000)
        self.assertEqual(response.json["result"]["ranking"][0]["record"], "shift")

    def test_limit_never_returns_partial_history(self):
        case = example()
        for shipment in case["shipments"]:
            shipment["candidates"] = None
        case["shipments"].extend([{**case["shipments"][0], "id": f"extra{i}"} for i in range(4)])
        response = self.client.post("/api/cases", json=case)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json["code"], "search_limit")
        self.assertEqual(len(self.client.get("/api/cases").json["cases"]), 1)

    def test_csv_formula_is_escaped_and_source_files_are_private(self):
        case = example()
        case["ingredient"] = "=1+1"
        case_id = self.client.post("/api/cases", json=case).json["id"]
        csv_text = self.client.get(f"/api/cases/{case_id}/distribution.csv").text
        self.assertIn("'=1+1", csv_text)
        self.assertEqual(self.client.get("/server.py").status_code, 404)
        with self.client.get("/") as page:
            self.assertEqual(page.status_code, 200)

    def test_time_weighted_ranking_prioritizes_packets_per_minute(self):
        case_data = example()
        case_data["retrieval_times"] = {"mixer": 45, "shift": 5}
        case_obj = Case(**case_data)
        res_priority = analyze(case_obj, [], rank_by="priority")
        self.assertEqual(res_priority["ranking"][0]["record"], "shift")
        self.assertEqual(res_priority["ranking"][0]["priority_score"], 1000.0)
        self.assertAlmostEqual(res_priority["ranking"][1]["priority_score"], 166.67, places=2)
        res_raw = analyze(case_obj, [], rank_by="worst_packets")
        self.assertEqual(res_raw["ranking"][0]["record"], "mixer")

    def test_joint_cpsat_reachability_matches_enumerated_scope(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "ambiguous-dispatch.json"
        case_obj = Case.model_validate_json(path.read_text())
        ev = [Evidence(revision=0, record="mixer", values=["R1"])]
        result = analyze(case_obj, ev)
        scope_ids = {row["id"] for row in result["distribution"]}
        reachable = verify_shipment_reachability_cpsat(case_obj, ev)
        self.assertEqual({sid for sid, ok in reachable.items() if ok}, scope_ids)
        self.assertEqual(scope_ids, {"D1", "D2"})

    def test_prd_endpoints_scenarios_benchmark_notice_paperwork_adversarial(self):
        scenarios_resp = self.client.get("/api/scenarios")
        self.assertEqual(scenarios_resp.status_code, 200)
        scenarios = scenarios_resp.json["scenarios"]
        self.assertEqual(len(scenarios), 4)

        # /api/analyze & /api/reveal on scenario 2 (time-weighted showcase)
        sc2_case = scenarios[1]["case"]
        an_resp = self.client.post("/api/analyze", json={"case": sc2_case})
        self.assertEqual(an_resp.status_code, 200)
        self.assertEqual(an_resp.json["result"]["solver_engine"], "OR-Tools CP-SAT")
        self.assertEqual(an_resp.json["result"]["ranking"][0]["record"], "shift")
        self.assertLess(an_resp.json["solve_time_ms"], 500.0)

        rev_resp = self.client.post("/api/reveal", json={
            "case": sc2_case, "evidence": [], "record": "shift", "values": ["Morning"],
        })
        self.assertEqual(rev_resp.status_code, 200)
        self.assertEqual(rev_resp.json["result"]["packets_in_scope"], 6000)

        # /api/notice
        notice_resp = self.client.post("/api/notice", json={"case": sc2_case, "evidence": [{"record": "shift", "values": ["Morning"]}]})
        self.assertEqual(notice_resp.status_code, 200)
        self.assertEqual(notice_resp.json["packets_in_scope"], 6000)
        self.assertEqual(notice_resp.json["packets_spared"], 12000)
        self.assertIn("FSSAI", notice_resp.json["notice_text"])

        # /api/benchmark (50 randomized trials)
        bench_resp = self.client.post("/api/benchmark", json={"trials": 50, "seed": 42})
        self.assertEqual(bench_resp.status_code, 200)
        bench = bench_resp.json
        self.assertEqual(bench["trials"], 50)
        self.assertEqual(bench["false_negatives"], 0)
        self.assertGreaterEqual(bench["record_reduction_vs_chronological_pct"], 40.0)
        self.assertTrue(bench["sub_500ms_sla_met"])

        # /api/adversarial/start + full reveal loop checking 0 false negatives
        adv_resp = self.client.post("/api/adversarial/start", json={"scenario_id": "milk-powder-p09", "seed": 7})
        self.assertEqual(adv_resp.status_code, 200)
        adv_data = adv_resp.json
        adv = adv_data["adversarial"]
        truth_exposed = set(adv["ground_truth"]["exposed_shipments"])
        ev = []
        res = adv_data["result"]
        while res["packets_in_scope"] > adv["ground_truth"]["target_packets"] and res["ranking"]:
            rec = res["ranking"][0]["record"]
            step_resp = self.client.post("/api/reveal", json={
                "case": adv_data["case"], "evidence": ev, "record": rec, "values": adv["masked_answers"][rec],
            })
            self.assertEqual(step_resp.status_code, 200)
            ev = step_resp.json["evidence"]
            res = step_resp.json["result"]
            self.assertTrue(truth_exposed <= {row["id"] for row in res["distribution"]})

        # /api/paperwork/extract (sample PDF extraction + multipart upload)
        pw_resp = self.client.post("/api/paperwork/extract", json={"case": sc2_case, "sample": "mixer_pdf", "run_id": "R2"})
        self.assertEqual(pw_resp.status_code, 200)
        pw = pw_resp.json
        self.assertTrue(pw["requires_human_verification"])
        self.assertEqual(pw["record_type"], "mixer")
        self.assertEqual(pw["suggested_values"], ["R2"])
        self.assertTrue(pw["lot_matches_case"])

        pdf_bytes = build_sample_pdf(Case(**sc2_case), "R3")
        mp_resp = self.client.post("/api/paperwork/extract", data={
            "case": json.dumps(sc2_case),
            "file": (io.BytesIO(pdf_bytes), "cold-room-mixer.pdf"),
        }, content_type="multipart/form-data")
        self.assertEqual(mp_resp.status_code, 200)
        self.assertEqual(mp_resp.json["suggested_values"], ["R3"])

        for asset in ("/", "/app.js", "/style.css", "/solver.js", "/check", "/check.html"):
            with self.client.get(asset) as resp:
                self.assertEqual(resp.status_code, 200)

    def test_cip_and_rework_propagation_mass_balance_and_cycle_validation(self):
        # Cycle detection returns 422 on API and ValueError on Case
        cyclic = example()
        cyclic["cip_edges"] = [
            {"edge_id": "c1", "mixer_id": "MX-1", "from_run_id": "R1", "to_run_id": "R2"},
        ]
        cyclic["rework_edges"] = [
            {"edge_id": "rw1", "from_run_id": "R2", "to_run_id": "R1"},
        ]
        self.assertEqual(self.client.post("/api/cases", json=cyclic).status_code, 422)

        # Scenario 4: Peanut Masala Bar Lot B88 with CIP + Rework + mass balance on direct_used only
        sc4 = get_scenario("peanut-bar-b88")["case"]
        case_obj = Case(**sc4)
        case_grams = case_obj.model_copy(update={
            "affected_count": None,
            "consumed_grams": 500,
            "runs": [r.model_copy(update={"min_grams": 500, "max_grams": 500}) for r in case_obj.runs],
        })
        ev_direct = [
            Evidence(revision=0, record="mixer", values=["R1"]),
            Evidence(revision=1, record="dispatch:D1", values=["R1"]),
            Evidence(revision=2, record="dispatch:D3", values=["R3"]),
        ]
        # With R1 direct and CIP uncleaned R1->R3, active rework R3->R5:
        ev_carry = ev_direct + [
            Evidence(revision=3, record="cip:cip_A_1_3", values=["not_cleaned"]),
            Evidence(revision=4, record="rework:rw_3_5", values=["reworked"]),
        ]
        res = analyze(case_grams, ev_carry)
        exposed_ids = {row["id"] for row in res["distribution"]}
        self.assertEqual(exposed_ids, {"D1", "D3", "D5"})
        # Direct mass balance stays 500g even though R3 and R5 are contaminated via carryover/rework
        for w in res["histories"]:
            self.assertEqual(sum(w["affected_runs"].values()), 500)
            self.assertEqual(w["contaminated_runs"], ["R1", "R3", "R5"])
        reachable = verify_shipment_reachability_cpsat(case_grams, ev_carry)
        self.assertEqual({sid for sid, ok in reachable.items() if ok}, exposed_ids)

        # Cleaned CIP on R1->R3 blocks carryover to D3 and rework to D5
        ev_cleaned = ev_direct + [
            Evidence(revision=3, record="cip:cip_A_1_3", values=["cleaned"]),
        ]
        res_clean = analyze(case_grams, ev_cleaned)
        self.assertEqual({row["id"] for row in res_clean["distribution"]}, {"D1"})

    def test_mus_conflict_diagnosis_is_minimal_and_returned_on_conflict(self):
        sc4 = get_scenario("peanut-bar-b88")["case"]
        case_obj = Case(**sc4)
        ev = [Evidence(revision=0, record="shift", values=["Morning"])]
        proposed = Evidence(revision=1, record="mixer", values=["R5"])  # R5 is Night
        diag = diagnose_conflict_mus(case_obj, ev, proposed_record=proposed)
        self.assertEqual(diag["status"], "conflict")
        self.assertTrue(diag["is_minimal"])
        core_records = {item.get("record") for item in diag["conflicting_items"]}
        self.assertTrue({"shift", "mixer"} <= core_records)

        # Dropping any evidence item from the minimal core restores feasibility
        self.assertEqual(diagnose_conflict_mus(case_obj, [proposed])["status"], "feasible")
        self.assertEqual(diagnose_conflict_mus(case_obj, ev)["status"], "feasible")

        # HTTP /api/diagnose and 409 enrichment on /api/reveal
        diag_resp = self.client.post("/api/diagnose", json={
            "case": sc4,
            "evidence": [{"record": "shift", "values": ["Morning"]}],
            "proposed_record": {"record": "mixer", "values": ["R5"]},
        })
        self.assertEqual(diag_resp.status_code, 200)
        self.assertTrue(diag_resp.json["is_minimal"])

        rev_conflict = self.client.post("/api/reveal", json={
            "case": sc4,
            "evidence": [{"record": "shift", "values": ["Morning"]}],
            "record": "mixer",
            "values": ["R5"],
        })
        self.assertEqual(rev_conflict.status_code, 409)
        self.assertIn("conflict_diagnosis", rev_conflict.json)

    def test_parallel_scheduling_and_financial_impact_on_scenario_4(self):
        sc4 = get_scenario("peanut-bar-b88")["case"]
        case_obj = Case(**sc4)
        res2 = analyze(case_obj, [], staff_count=2)
        pp = res2["parallel_plan"]
        self.assertIsNotNone(pp)
        self.assertEqual(pp["staff_count"], 2)
        self.assertEqual(len(pp["assignments"]), 2)
        expected_wall = max(a["retrieval_time_min"] for a in pp["assignments"])
        self.assertEqual(pp["wall_clock_min"], expected_wall)

        # Verify signature-grouping matches brute-force outcome enumeration for that bundle
        from collections import defaultdict
        from recall.solver import enumerate_histories
        histories, _ = enumerate_histories(case_obj, [])
        bundle = [a["record"] for a in pp["assignments"]]
        weights = {s.id: s.packets for s in case_obj.shipments}
        groups = defaultdict(set)
        for h in histories:
            sig = tuple(h.answers[r] for r in bundle)
            groups[sig].update(h.exposed)
        brute_worst = max(sum(weights[sid] for sid in ex) for ex in groups.values())
        self.assertEqual(pp["worst_case_packets"], brute_worst)

        # Staff count = 3
        res3 = analyze(case_obj, [], staff_count=3)
        self.assertEqual(res3["parallel_plan"]["staff_count"], 3)

        # Financial impact sum invariant
        res_narrow = analyze(case_obj, [Evidence(revision=0, record="shift", values=["Morning"])])
        fin = res_narrow["financial_impact"]
        self.assertAlmostEqual(
            fin["confirmed_risk_inr"] + fin["possible_risk_inr"] + fin["spared_value_inr"],
            fin["total_value_inr"],
            places=2,
        )

    def test_vision_paperwork_fallback_and_mocked_vision_llm(self):
        sc4 = get_scenario("peanut-bar-b88")["case"]
        case_obj = Case(**sc4)
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False):
            fb = parse_paperwork(case_obj, filename="cip-note.txt", text_override="CIP LOG cip_A_1_3 STATUS: CLEANED LOT B88")
            self.assertEqual(fb["extraction_engine"], "regex_fallback")
            self.assertTrue(fb["requires_human_verification"])
            self.assertEqual(fb["record_type"], "cip")
            self.assertEqual(fb["record_key"], "cip:cip_A_1_3")
            self.assertEqual(fb["proposed_value"], ["cleaned"])

        mock_payload = {
            "candidates": [{
                "content": {
                    "parts": [{
                        "text": json.dumps({
                            "record_type": "cip",
                            "target_id": "cip_A_1_3",
                            "record_key": "cip:cip_A_1_3",
                            "proposed_value": ["not_cleaned"],
                            "detected_lot": "B88",
                            "fields": [{"name": "cip_status", "value": "not_cleaned", "confidence": 0.62, "note": "smudged"}],
                            "raw_transcript": "CIP A 1->3 skipped wash",
                            "warnings": ["Smudged ink near timestamp"],
                        })
                    }]
                }
            }]
        }
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}, clear=False):
            with patch("recall.paperwork.requests.post") as post_mock:
                post_mock.return_value.status_code = 200
                post_mock.return_value.json.return_value = mock_payload
                vis = parse_paperwork(case_obj, filename="photo.jpg", raw_bytes=b"\xff\xd8\xff\xe0fakejpg")
                self.assertEqual(vis["extraction_engine"], "vision_llm")
                self.assertTrue(vis["requires_human_verification"])
                self.assertEqual(vis["record_key"], "cip:cip_A_1_3")
                self.assertEqual(vis["proposed_value"], ["not_cleaned"])
                self.assertEqual(vis["confidence"], "manual_review")
                self.assertTrue(vis["warnings"])

    def test_public_shopkeeper_check_and_offline_qr_svg(self):
        sc4 = get_scenario("peanut-bar-b88")["case"]
        created = self.client.post("/api/cases", json=sc4)
        self.assertEqual(created.status_code, 201)
        cid = created.json["id"]
        share_code = created.json["share_code"]

        # Reveal R1 direct + D1 from R1; leave cip_A_1_3 open -> D1 QUARANTINE_NOW, D3/D4 HOLD_VERIFY, D5/D6 CLEARED_SAFE (Wait: if cip_A_1_3 open, R3 can propagate via rw_3_5 to D5; so D6 is CLEARED_SAFE!)
        r1 = self.client.post(f"/api/cases/{cid}/evidence", json={"revision": 0, "record": "mixer", "values": ["R1"]})
        self.assertEqual(r1.status_code, 200)
        r2 = self.client.post(f"/api/cases/{cid}/evidence", json={"revision": 1, "record": "dispatch:D1", "values": ["R1"]})
        self.assertEqual(r2.status_code, 200)

        # D1 is QUARANTINE_NOW, D3 is HOLD_VERIFY (cip_A_1_3 open), D6 is CLEARED_SAFE
        chk_d1 = self.client.get(f"/api/check?code={share_code}&lot=D1").json
        self.assertEqual(chk_d1["verdict"]["status"], "QUARANTINE_NOW")
        chk_d3 = self.client.get(f"/api/check?code={share_code}&lot=D3").json
        self.assertEqual(chk_d3["verdict"]["status"], "HOLD_VERIFY")
        chk_d6 = self.client.get(f"/api/check?code={share_code}&lot=D6").json
        self.assertEqual(chk_d6["verdict"]["status"], "CLEARED_SAFE")
        self.assertTrue(chk_d6["verdict"]["zero_fn_verified"])

        # Ensure zero private contact fields leak in /api/check
        raw_check = json.dumps(chk_d1)
        for pii in ("recipient", "address", "phone", "Deccan NutriMart", "+91-20"):
            self.assertNotIn(pii, raw_check)

        # Verify offline SVG QR code generated inside /notice
        notice = self.client.get(f"/api/cases/{cid}/notice").json
        self.assertIn("<svg", notice["qr_svg"])
        self.assertIn(f"/check?code={share_code}", notice["check_url"])
