import random
import time

from .models import Case, Evidence
from .solver import analyze


CITIES = [
    "Kochi", "Chennai", "Bengaluru", "Hyderabad", "Mumbai", "Pune",
    "Ahmedabad", "Surat", "Jaipur", "Lucknow", "Nagpur", "Indore",
]


def _build_random_case(rng: random.Random, trial_idx: int) -> Case:
    n_runs = rng.randint(4, 6)
    shifts_pool = ["Morning", "Afternoon"] if n_runs <= 4 else ["Morning", "Afternoon", "Night"]
    runs = []
    for i in range(n_runs):
        shift = shifts_pool[i * len(shifts_pool) // n_runs]
        runs.append({
            "id": f"R{i + 1}",
            "shift": shift,
            "lot": f"F{100 + trial_idx * 10 + i + 1}",
            "mixer_id": f"MX-{(i % 2) + 1}",
            "capacity": 2500,
        })

    affected_count = 1 if n_runs <= 5 else rng.choice([1, 2])
    n_shipments = n_runs
    ambiguous_pairs = rng.randint(1, n_runs // 2)
    shipments = []
    cities = rng.sample(CITIES, n_shipments)
    for i in range(n_shipments):
        pair_idx = i // 2
        if pair_idx < ambiguous_pairs and (i - (i % 2) + 1) < n_runs:
            base = i - (i % 2)
            candidates = [f"R{base + 1}", f"R{base + 2}"]
        else:
            candidates = [f"R{i + 1}"]
        shipments.append({
            "id": f"D{i + 1}",
            "destination": cities[i],
            "packets": 2500,
            "candidates": candidates,
        })

    retrieval_times = {
        "mixer": float(rng.choice([25, 30, 40, 45])),
        "shift": float(rng.choice([6, 8, 10, 12])),
    }
    for s in shipments:
        if len(s["candidates"]) > 1:
            retrieval_times["dispatch:" + s["id"]] = float(rng.choice([3, 4, 5, 6]))

    return Case(
        ingredient="Spice mix",
        lot=f"T{trial_idx + 1:02d}",
        runs=runs,
        shipments=shipments,
        affected_count=affected_count,
        retrieval_times=retrieval_times,
    )


def _truth_answer_map(case: Case, truth_witness: dict) -> dict[str, list[str]]:
    affected_ids = sorted(truth_witness["affected_runs"].keys())
    runs_by_id = {r.id: r for r in case.runs}
    answers = {
        "mixer": affected_ids,
        "shift": sorted({runs_by_id[rid].shift for rid in affected_ids}),
    }
    for s in case.shipments:
        if s.candidates and len(s.candidates) > 1:
            answers["dispatch:" + s.id] = [truth_witness["origins"][s.id]]
    return answers


def _chronological_order(case: Case) -> list[str]:
    # Typical factory audit checks shift log, then dispatch registers chronologically, then deep mixer binder.
    dispatches = ["dispatch:" + s.id for s in case.shipments if s.candidates and len(s.candidates) > 1]
    return dispatches + ["shift", "mixer"]


def run_benchmark(trials: int = 50, seed: int = 42) -> dict:
    rng = random.Random(seed)
    trials = max(10, min(trials, 200))

    rl_records_total = 0
    chrono_records_total = 0
    rand_records_total = 0
    rl_time_total = 0.0
    chrono_time_total = 0.0
    rand_time_total = 0.0
    false_negatives = 0
    solve_latencies_ms: list[float] = []
    trial_rows = []

    for idx in range(trials):
        case = _build_random_case(rng, idx)
        t0 = time.perf_counter()
        init_res = analyze(case, [])
        solve_latencies_ms.append((time.perf_counter() - t0) * 1000)

        from .solver import enumerate_histories
        histories, _ = enumerate_histories(case, [])
        truth = rng.choice(histories)
        truth_witness = truth.witness()
        truth_exposed = set(truth_witness["exposed_shipments"])
        truth_answers = _truth_answer_map(case, truth_witness)

        # Target optimal achievable scope (only confirmed packets remain).
        target_packets = sum(s.packets for s in case.shipments if s.id in truth_exposed)

        # 1. RecallLens adaptive minimax strategy
        rl_evidence: list[Evidence] = []
        rl_res = init_res
        rl_steps = 0
        rl_minutes = 0.0
        while rl_res["packets_in_scope"] > target_packets and rl_res["ranking"]:
            top = rl_res["ranking"][0]
            if top["guaranteed_reduction"] == 0 and not rl_res.get("two_step_plan"):
                # Even if single-step tie, follow two-step plan if available else top record
                rec = top["record"]
            elif top["guaranteed_reduction"] == 0 and rl_res.get("two_step_plan"):
                rec = rl_res["two_step_plan"]["first_record"]
            else:
                rec = top["record"]
            rl_steps += 1
            rl_minutes += float(case.retrieval_times.get(rec, 10.0))
            rl_evidence.append(Evidence(revision=len(rl_evidence), record=rec, values=truth_answers[rec]))
            t_step = time.perf_counter()
            rl_res = analyze(case, rl_evidence)
            solve_latencies_ms.append((time.perf_counter() - t_step) * 1000)

            current_ids = {row["id"] for row in rl_res["distribution"]}
            if not truth_exposed <= current_ids:
                false_negatives += 1

        # 2. Chronological baseline (fixed order: dispatches -> shift -> mixer)
        chrono_evidence: list[Evidence] = []
        chrono_res = init_res
        chrono_steps = 0
        chrono_minutes = 0.0
        for rec in _chronological_order(case):
            if chrono_res["packets_in_scope"] <= target_packets:
                break
            chrono_steps += 1
            chrono_minutes += float(case.retrieval_times.get(rec, 10.0))
            chrono_evidence.append(Evidence(revision=len(chrono_evidence), record=rec, values=truth_answers[rec]))
            chrono_res = analyze(case, chrono_evidence)

        # 3. Random lookup baseline
        rand_order = list(truth_answers.keys())
        rng.shuffle(rand_order)
        rand_evidence: list[Evidence] = []
        rand_res = init_res
        rand_steps = 0
        rand_minutes = 0.0
        for rec in rand_order:
            if rand_res["packets_in_scope"] <= target_packets:
                break
            rand_steps += 1
            rand_minutes += float(case.retrieval_times.get(rec, 10.0))
            rand_evidence.append(Evidence(revision=len(rand_evidence), record=rec, values=truth_answers[rec]))
            rand_res = analyze(case, rand_evidence)

        rl_records_total += rl_steps
        chrono_records_total += chrono_steps
        rand_records_total += rand_steps
        rl_time_total += rl_minutes
        chrono_time_total += chrono_minutes
        rand_time_total += rand_minutes

        if len(trial_rows) < 20:
            trial_rows.append({
                "trial": idx + 1,
                "runs": len(case.runs),
                "affected_count": case.affected_count,
                "initial_packets": init_res["packets_in_scope"],
                "final_packets": rl_res["packets_in_scope"],
                "recalllens_records": rl_steps,
                "chronological_records": chrono_steps,
                "random_records": rand_steps,
                "recalllens_min": round(rl_minutes, 1),
                "chronological_min": round(chrono_minutes, 1),
                "false_negatives": 0 if truth_exposed <= {r["id"] for r in rl_res["distribution"]} else 1,
            })

    avg_rl_rec = round(rl_records_total / trials, 2)
    avg_chrono_rec = round(chrono_records_total / trials, 2)
    avg_rand_rec = round(rand_records_total / trials, 2)
    avg_rl_min = round(rl_time_total / trials, 1)
    avg_chrono_min = round(chrono_time_total / trials, 1)
    avg_rand_min = round(rand_time_total / trials, 1)

    record_reduction_pct = round(100.0 * (1.0 - (avg_rl_rec / avg_chrono_rec)), 1) if avg_chrono_rec else 0.0
    time_saved_pct = round(100.0 * (1.0 - (avg_rl_min / avg_chrono_min)), 1) if avg_chrono_min else 0.0
    avg_solve_ms = round(sum(solve_latencies_ms) / len(solve_latencies_ms), 2) if solve_latencies_ms else 0.0
    max_solve_ms = round(max(solve_latencies_ms), 2) if solve_latencies_ms else 0.0

    return {
        "trials": trials,
        "seed": seed,
        "false_negatives": false_negatives,
        "false_negative_rate": round(false_negatives / trials, 4),
        "avg_records_recalllens": avg_rl_rec,
        "avg_records_chronological": avg_chrono_rec,
        "avg_records_random": avg_rand_rec,
        "record_reduction_vs_chronological_pct": record_reduction_pct,
        "avg_time_recalllens_min": avg_rl_min,
        "avg_time_chronological_min": avg_chrono_min,
        "avg_time_random_min": avg_rand_min,
        "time_saved_vs_chronological_pct": time_saved_pct,
        "avg_solve_ms": avg_solve_ms,
        "max_solve_ms": max_solve_ms,
        "sub_500ms_sla_met": max_solve_ms < 500.0,
        "sample_trials": trial_rows,
    }


def generate_adversarial_trial(case: Case, seed: int | None = None) -> dict:
    from .solver import enumerate_histories
    histories, records = enumerate_histories(case, [])
    rng = random.Random(seed)
    truth = rng.choice(histories)
    witness = truth.witness()
    answers = _truth_answer_map(case, witness)
    hidden_records = [rec for rec in records if rec in answers]
    return {
        "seed": seed,
        "hidden_records": hidden_records,
        "masked_answers": answers,
        "ground_truth": {
            "affected_runs": sorted(witness["affected_runs"].keys()),
            "origins": witness["origins"],
            "exposed_shipments": witness["exposed_shipments"],
            "target_packets": sum(
                s.packets for s in case.shipments if s.id in set(witness["exposed_shipments"])
            ),
        },
    }
