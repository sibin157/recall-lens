from collections import defaultdict
from dataclasses import dataclass
import time

from ortools.sat.python import cp_model

from .models import Case, Evidence


DEFAULT_RETRIEVAL_TIME = 10.0

MAX_HISTORIES = 50_000


class Conflict(ValueError):
    """The proposed evidence contradicts the case."""


class SearchLimit(ValueError):
    """The search could not certify a complete result."""


@dataclass(frozen=True)
class History:
    amounts: dict[str, int | None]
    origins: dict[str, str]
    exposed: frozenset[str]
    answers: dict[str, tuple[str, ...]]

    def witness(self):
        return {
            "affected_runs": self.amounts,
            "origins": self.origins,
            "exposed_shipments": sorted(self.exposed),
        }


def retrieval_time_for(case: Case, record: str) -> float:
    if record in case.retrieval_times:
        return float(case.retrieval_times[record])
    return DEFAULT_RETRIEVAL_TIME


def record_label_for(case: Case, record: str) -> str:
    if record in case.record_labels:
        return case.record_labels[record]
    if record == "mixer":
        return "Mixer log"
    if record == "shift":
        return "Shift log"
    if record.startswith("dispatch:"):
        return f"Dispatch · {record[9:]}"
    return record


def _canonical_amounts(case: Case, chosen_ids: list[str]) -> dict[str, int | None]:
    if case.consumed_grams is None:
        return {rid: None for rid in chosen_ids}
    runs_by_id = {r.id: r for r in case.runs}
    chosen_runs = [runs_by_id[rid] for rid in chosen_ids]
    remaining = case.consumed_grams - sum(r.min_grams for r in chosen_runs)
    amounts: dict[str, int | None] = {}
    for run in chosen_runs:
        extra = min(remaining, run.max_grams - run.min_grams)
        amounts[run.id] = run.min_grams + extra
        remaining -= extra
    return amounts


class _StockCollector(cp_model.CpSolverSolutionCallback):
    def __init__(self, case: Case, run_vars: dict[str, cp_model.IntVar], runs_by_id: dict[str, object]):
        super().__init__()
        self.case = case
        self.run_vars = run_vars
        self.runs_by_id = runs_by_id
        self.results: list[tuple[dict[str, int | None], dict[str, tuple[str, ...]]]] = []
        self.limit_exceeded = False

    def on_solution_callback(self):
        if len(self.results) >= MAX_HISTORIES:
            self.limit_exceeded = True
            self.StopSearch()
            return
        chosen_ids = [run.id for run in self.case.runs if self.Value(self.run_vars[run.id])]
        amounts = _canonical_amounts(self.case, chosen_ids)
        answers = {
            "mixer": tuple(sorted(chosen_ids)),
            "shift": tuple(sorted({self.runs_by_id[rid].shift for rid in chosen_ids})),
        }
        self.results.append((amounts, answers))


class _AssignmentCollector(cp_model.CpSolverSolutionCallback):
    def __init__(self, shipments, sources, assign_vars, dispatch_records, stock_count: int):
        super().__init__()
        self.shipments = shipments
        self.sources = sources
        self.assign_vars = assign_vars
        self.dispatch_records = dispatch_records
        self.stock_count = stock_count
        self.results: list[tuple[dict[str, str], dict[str, tuple[str, ...]]]] = []
        self.limit_exceeded = False

    def on_solution_callback(self):
        if (len(self.results) + 1) * self.stock_count > MAX_HISTORIES:
            self.limit_exceeded = True
            self.StopSearch()
            return
        origins: dict[str, str] = {}
        for shipment in self.shipments:
            for rid in self.sources[shipment.id]:
                if self.Value(self.assign_vars[(shipment.id, rid)]):
                    origins[shipment.id] = rid
                    break
        answers = {record: (origins[record[9:]],) for record in self.dispatch_records}
        self.results.append((origins, answers))


def _solve_stock_cpsat(case: Case, known: dict[str, tuple[str, ...] | None]):
    runs_by_id = {r.id: r for r in case.runs}
    model = cp_model.CpModel()
    u = {r.id: model.NewBoolVar(f"u_{r.id}") for r in case.runs}

    for run in case.runs:
        if run.used is True:
            model.Add(u[run.id] == 1)
        elif run.used is False:
            model.Add(u[run.id] == 0)

    if case.affected_count is not None:
        model.Add(sum(u.values()) == case.affected_count)
    else:
        model.Add(sum(u.values()) >= 1)

    if case.consumed_grams is not None:
        model.Add(sum(r.min_grams * u[r.id] for r in case.runs) <= case.consumed_grams)
        model.Add(sum(r.max_grams * u[r.id] for r in case.runs) >= case.consumed_grams)

    known_mixer = known.get("mixer")
    if known_mixer is not None:
        mixer_set = set(known_mixer)
        if not mixer_set <= set(runs_by_id):
            raise Conflict("Invalid run ID in mixer evidence")
        for run in case.runs:
            model.Add(u[run.id] == (1 if run.id in mixer_set else 0))

    known_shift = known.get("shift")
    if known_shift is not None:
        shift_runs: dict[str, list[str]] = defaultdict(list)
        for run in case.runs:
            shift_runs[run.shift].append(run.id)
        shift_set = set(known_shift)
        if not shift_set <= set(shift_runs):
            raise Conflict("Invalid shift in shift evidence")
        for shift_name, run_ids in shift_runs.items():
            if shift_name in shift_set:
                model.Add(sum(u[rid] for rid in run_ids) >= 1)
            else:
                for rid in run_ids:
                    model.Add(u[rid] == 0)

    solver = cp_model.CpSolver()
    solver.parameters.enumerate_all_solutions = True
    solver.parameters.num_search_workers = 1
    collector = _StockCollector(case, u, runs_by_id)
    status = solver.Solve(model, collector)

    if collector.limit_exceeded:
        raise SearchLimit("Too many affected run combinations. Add verified constraints before retrying.")
    if status == cp_model.INFEASIBLE or not collector.results:
        raise Conflict("No route satisfies the stock and record constraints")
    if status != cp_model.OPTIMAL:
        raise SearchLimit("Solver could not certify all affected run combinations.")
    return collector.results


def _solve_assignments_cpsat(case: Case, sources: dict[str, list[str]], dispatch_records: list[str], stock_count: int):
    model = cp_model.CpModel()
    assign_vars: dict[tuple[str, str], cp_model.IntVar] = {}
    shipments = sorted(case.shipments, key=lambda s: (len(sources[s.id]), -s.packets))

    for shipment in shipments:
        choices = []
        for rid in sources[shipment.id]:
            var = model.NewBoolVar(f"assign_{shipment.id}_{rid}")
            assign_vars[(shipment.id, rid)] = var
            choices.append(var)
        model.AddExactlyOne(choices)

    for run in case.runs:
        if run.capacity is None:
            continue
        terms = [
            shipment.packets * assign_vars[(shipment.id, run.id)]
            for shipment in shipments
            if run.id in sources[shipment.id]
        ]
        if terms:
            model.Add(sum(terms) <= run.capacity)

    solver = cp_model.CpSolver()
    solver.parameters.enumerate_all_solutions = True
    solver.parameters.num_search_workers = 1
    collector = _AssignmentCollector(shipments, sources, assign_vars, dispatch_records, stock_count)
    status = solver.Solve(model, collector)

    if collector.limit_exceeded:
        raise SearchLimit("Too many possible routes. Add verified constraints before retrying.")
    if status == cp_model.INFEASIBLE or not collector.results:
        raise Conflict("No route satisfies the stock, capacity and record constraints")
    if status != cp_model.OPTIMAL:
        raise SearchLimit("Solver could not certify all shipment routes.")
    return collector.results


def enumerate_histories(case: Case, evidence: list[Evidence]):
    runs = {r.id: r for r in case.runs}
    sources = {s.id: s.candidates or list(runs) for s in case.shipments}
    dispatch_records = ["dispatch:" + sid for sid, ids in sources.items() if len(ids) > 1]
    records = ["mixer", "shift"] + dispatch_records

    known: dict[str, tuple[str, ...] | None] = {}
    for entry in evidence:
        if entry.record not in records or entry.record in known:
            raise Conflict("Unknown or already recorded document")
        known[entry.record] = tuple(sorted(entry.values)) if entry.values else None

    for sid, candidates in sources.items():
        answer = known.get("dispatch:" + sid)
        if answer:
            if len(answer) != 1 or answer[0] not in candidates:
                raise Conflict("Invalid shipment origin")
            sources[sid] = list(answer)

    stock = _solve_stock_cpsat(case, known)
    assignments = _solve_assignments_cpsat(case, sources, dispatch_records, len(stock))

    histories = []
    for amounts, stock_answers in stock:
        for origins, dispatch_answers in assignments:
            exposed = frozenset(sid for sid, origin in origins.items() if origin in amounts)
            histories.append(History(amounts, origins, exposed, stock_answers | dispatch_answers))
    return histories, [record for record in records if record not in known]


def verify_shipment_reachability_cpsat(case: Case, evidence: list[Evidence]) -> dict[str, bool]:
    """Independent joint CP-SAT reachability check certifying zero false negatives."""
    runs = {r.id: r for r in case.runs}
    sources = {s.id: s.candidates or list(runs) for s in case.shipments}
    records = ["mixer", "shift"] + ["dispatch:" + sid for sid, ids in sources.items() if len(ids) > 1]
    known = {e.record: (tuple(sorted(e.values)) if e.values else None) for e in evidence if e.record in records}
    for sid, candidates in sources.items():
        answer = known.get("dispatch:" + sid)
        if answer and len(answer) == 1 and answer[0] in candidates:
            sources[sid] = list(answer)

    reachable: dict[str, bool] = {}
    for target in case.shipments:
        model = cp_model.CpModel()
        u = {r.id: model.NewBoolVar(f"u_{r.id}") for r in case.runs}
        g = {}
        for r in case.runs:
            if r.used is True:
                model.Add(u[r.id] == 1)
            elif r.used is False:
                model.Add(u[r.id] == 0)
            if case.consumed_grams is not None:
                gv = model.NewIntVar(0, r.max_grams, f"g_{r.id}")
                model.Add(gv >= r.min_grams).OnlyEnforceIf(u[r.id])
                model.Add(gv <= r.max_grams).OnlyEnforceIf(u[r.id])
                model.Add(gv == 0).OnlyEnforceIf(u[r.id].Not())
                g[r.id] = gv
        if case.affected_count is not None:
            model.Add(sum(u.values()) == case.affected_count)
        else:
            model.Add(sum(u.values()) >= 1)
        if case.consumed_grams is not None:
            model.Add(sum(g.values()) == case.consumed_grams)
        if known.get("mixer") is not None:
            mixer_set = set(known["mixer"] or ())
            for r in case.runs:
                model.Add(u[r.id] == (1 if r.id in mixer_set else 0))
        if known.get("shift") is not None:
            shift_set = set(known["shift"] or ())
            by_shift = defaultdict(list)
            for r in case.runs:
                by_shift[r.shift].append(r.id)
            for sh, rids in by_shift.items():
                if sh in shift_set:
                    model.Add(sum(u[rid] for rid in rids) >= 1)
                else:
                    for rid in rids:
                        model.Add(u[rid] == 0)

        assign = {}
        for s in case.shipments:
            vars_s = []
            for rid in sources[s.id]:
                var = model.NewBoolVar(f"a_{s.id}_{rid}")
                assign[(s.id, rid)] = var
                vars_s.append(var)
            model.AddExactlyOne(vars_s)
        for r in case.runs:
            if r.capacity is not None:
                terms = [s.packets * assign[(s.id, r.id)] for s in case.shipments if r.id in sources[s.id]]
                if terms:
                    model.Add(sum(terms) <= r.capacity)

        # Force target shipment to receive from an affected run:
        # exists rid in sources[target.id]: u[rid] == 1 AND assign[(target.id, rid)] == 1
        hit_vars = []
        for rid in sources[target.id]:
            hv = model.NewBoolVar(f"hit_{rid}")
            model.AddBoolAnd([u[rid], assign[(target.id, rid)]]).OnlyEnforceIf(hv)
            hit_vars.append(hv)
        model.Add(sum(hit_vars) >= 1)

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = 2.0
        status = solver.Solve(model)
        # Zero-False-Negative invariant: only exclude on proven INFEASIBLE.
        reachable[target.id] = status != cp_model.INFEASIBLE
    return reachable


def _build_flow_graph(case: Case, history: History) -> dict:
    runs_by_id = {r.id: r for r in case.runs}
    shipments_by_id = {s.id: s for s in case.shipments}
    affected_runs = sorted(history.amounts)
    run_nodes = [
        {
            "id": rid,
            "shift": runs_by_id[rid].shift,
            "finished_lot": runs_by_id[rid].lot,
            "mixer_id": runs_by_id[rid].mixer_id,
            "grams": history.amounts[rid],
        }
        for rid in affected_runs
    ]
    shipment_nodes = []
    for sid in sorted(history.exposed):
        s = shipments_by_id[sid]
        shipment_nodes.append({
            "id": sid,
            "origin_run": history.origins[sid],
            "destination": s.destination,
            "packets": s.packets,
            "finished_lot": runs_by_id[history.origins[sid]].lot,
        })
    return {
        "ingredient": case.ingredient,
        "batch_lot": case.lot,
        "runs": run_nodes,
        "shipments": shipment_nodes,
    }


def analyze_timed(case: Case, evidence: list[Evidence], offset: int = 0, rank_by: str | None = None):
    t0 = time.perf_counter()
    result = analyze(case, evidence, offset=offset, rank_by=rank_by)
    return result, round((time.perf_counter() - t0) * 1000, 2)


def analyze(case: Case, evidence: list[Evidence], offset: int = 0, rank_by: str | None = None):
    histories, records = enumerate_histories(case, evidence)
    weights = {s.id: s.packets for s in case.shipments}
    scope = set().union(*(h.exposed for h in histories))
    total = sum(weights[sid] for sid in scope)
    total_all_packets = sum(s.packets for s in case.shipments)
    distribution = []
    cleared_shipments = []
    for shipment in case.shipments:
        sid = shipment.id
        if sid not in scope:
            cleared_shipments.append(shipment.model_dump())
            continue
        possible = [h for h in histories if sid in h.exposed]
        excluded = next((h for h in histories if sid not in h.exposed), None)
        distribution.append({
            **shipment.model_dump(),
            "exposure": "possible" if excluded else "confirmed",
            "possible_origins": sorted({h.origins[sid] for h in possible}),
            "included_witness": possible[0].witness(),
            "excluded_witness": excluded.witness() if excluded else None,
        })

    def partition(group, record):
        groups = defaultdict(list)
        for history in group:
            groups[history.answers[record]].append(history)
        if record in case.possibly_unreadable:
            groups[None] = group
        return groups

    def packets(group):
        # One shipment may appear in multiple histories. Count it only once.
        return sum(weights[sid] for sid in set().union(*(h.exposed for h in group)))

    ranking = []
    plan = []
    # The optional two-step analysis is quadratic in the number of documents.
    can_plan = len(histories) * len(records) ** 2 <= 2_000_000
    for record in records:
        outcomes = []
        branches = []
        ret_time = retrieval_time_for(case, record)
        for values, group in partition(histories, record).items():
            remaining = packets(group)
            outcomes.append({"values": values, "packets": remaining, "histories": len(group)})
            if can_plan and len(records) > 1:
                best = remaining
                next_record = None
                for other in records:
                    if other == record:
                        continue
                    worst = max(packets(g) for g in partition(group, other).values())
                    if worst < best:
                        best, next_record = worst, other
                branches.append({"values": values, "next_record": next_record, "worst_packets": best})
        outcomes.sort(key=lambda item: -item["packets"])
        worst = outcomes[0]["packets"]
        reduction = total - worst
        priority_score = round(reduction / ret_time, 2)
        ranking.append({
            "record": record,
            "label": record_label_for(case, record),
            "retrieval_time_min": ret_time,
            "worst_packets": worst,
            "guaranteed_reduction": reduction,
            "priority_score": priority_score,
            "outcomes": outcomes,
        })
        if branches:
            plan_worst = max(b["worst_packets"] for b in branches)
            plan.append({
                "first_record": record,
                "first_label": record_label_for(case, record),
                "first_retrieval_time_min": ret_time,
                "branches": branches,
                "worst_packets": plan_worst,
                "priority_score": round((total - plan_worst) / ret_time, 2),
            })

    mode = rank_by or case.rank_mode
    if mode == "worst_packets":
        ranking.sort(key=lambda item: (item["worst_packets"], item["retrieval_time_min"]))
    else:
        ranking.sort(key=lambda item: (-item["priority_score"], item["worst_packets"], item["retrieval_time_min"]))
    plan.sort(key=lambda item: (item["worst_packets"], item["first_retrieval_time_min"]))

    first = histories[offset % len(histories)]
    second = next((h for h in histories if h.exposed != first.exposed), None)
    if second is None and len(histories) > 1:
        second = histories[(offset + 1) % len(histories)]

    competing_histories = []
    for label, hist in zip(("History A", "History B"), (first, second)):
        if hist is not None:
            competing_histories.append({
                "label": label,
                **hist.witness(),
                "flow_graph": _build_flow_graph(case, hist),
            })

    return {
        "solver_engine": "OR-Tools CP-SAT",
        "rank_mode": mode,
        "history_count": len(histories),
        "packets_in_scope": total,
        "total_packets": total_all_packets,
        "packets_spared": total_all_packets - total,
        "distribution": distribution,
        "cleared_shipments": cleared_shipments,
        "histories": [h.witness() for h in (first, second) if h],
        "competing_histories": competing_histories,
        "ranking": ranking,
        "two_step_plan": plan[0] if plan else None,
        "planning_limited": not can_plan,
    }
