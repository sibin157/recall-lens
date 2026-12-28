from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations, product
import time

from ortools.sat.python import cp_model

from .models import Case, Evidence


DEFAULT_RETRIEVAL_TIME = 10.0

MAX_HISTORIES = 50_000


class Conflict(ValueError):
    """The proposed evidence contradicts the case."""

    def __init__(self, message: str, diagnosis: dict | None = None):
        super().__init__(message)
        self.diagnosis = diagnosis


class SearchLimit(ValueError):
    """The search could not certify a complete result."""


@dataclass(frozen=True)
class History:
    amounts: dict[str, int | None]
    contaminated: frozenset[str]
    origins: dict[str, str]
    exposed: frozenset[str]
    answers: dict[str, tuple[str, ...]]
    cip_states: dict[str, str]
    rework_states: dict[str, str]

    def witness(self):
        return {
            "affected_runs": self.amounts,
            "contaminated_runs": sorted(self.contaminated),
            "origins": self.origins,
            "exposed_shipments": sorted(self.exposed),
            "cip_states": self.cip_states,
            "rework_states": self.rework_states,
        }


@dataclass
class _AssumptionItem:
    id: str
    kind: str  # "evidence" | "physics"
    label: str
    asserted_value: str
    source: str
    var: cp_model.IntVar
    record: str | None = None
    edge_id: str | None = None


def retrieval_time_for(case: Case, record: str) -> float:
    if record in case.retrieval_times:
        return float(case.retrieval_times[record])
    if record.startswith("cip:"):
        eid = record[4:]
        edge = next((e for e in case.cip_edges if e.edge_id == eid), None)
        if edge:
            return float(edge.retrieval_time_min)
    if record.startswith("rework:"):
        eid = record[7:]
        edge = next((e for e in case.rework_edges if e.edge_id == eid), None)
        if edge:
            return float(edge.retrieval_time_min)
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
    if record.startswith("cip:"):
        eid = record[4:]
        edge = next((e for e in case.cip_edges if e.edge_id == eid), None)
        if edge:
            return edge.label or f"CIP Log · {edge.mixer_id} ({edge.from_run_id} → {edge.to_run_id})"
        return f"CIP Log · {eid}"
    if record.startswith("rework:"):
        eid = record[7:]
        edge = next((e for e in case.rework_edges if e.edge_id == eid), None)
        if edge:
            return edge.label or f"Rework Sheet · {edge.from_run_id} → {edge.to_run_id}"
        return f"Rework Sheet · {eid}"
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


def _all_record_ids(case: Case) -> tuple[list[str], list[str], list[str], list[str]]:
    runs = {r.id: r for r in case.runs}
    sources = {s.id: s.candidates or list(runs) for s in case.shipments}
    dispatch_records = ["dispatch:" + sid for sid, ids in sources.items() if len(ids) > 1]
    cip_records = ["cip:" + e.edge_id for e in case.cip_edges]
    rework_records = ["rework:" + e.edge_id for e in case.rework_edges]
    return ["mixer", "shift"] + dispatch_records + cip_records + rework_records, dispatch_records, cip_records, rework_records


def _validate_known_evidence(case: Case, evidence: list[Evidence]):
    records, _, _, _ = _all_record_ids(case)
    runs = {r.id for r in case.runs}
    sources = {s.id: s.candidates or list(runs) for s in case.shipments}
    known: dict[str, tuple[str, ...] | None] = {}
    for entry in evidence:
        if entry.record not in records:
            raise Conflict("Unknown document in evidence")
        if entry.record in known:
            raise Conflict("Duplicate document in evidence")
        vals = tuple(sorted(entry.values)) if entry.values else None
        if vals is not None:
            if entry.record == "mixer" and not set(vals) <= runs:
                raise Conflict("Invalid run ID in mixer evidence")
            elif entry.record == "shift" and not set(vals) <= {r.shift for r in case.runs}:
                raise Conflict("Invalid shift in shift evidence")
            elif entry.record.startswith("dispatch:"):
                sid = entry.record[9:]
                if len(vals) != 1 or vals[0] not in sources[sid]:
                    raise Conflict("Invalid shipment origin")
            elif entry.record.startswith("cip:"):
                if vals not in (("cleaned",), ("not_cleaned",)):
                    raise Conflict("Invalid CIP log value (expected 'cleaned' or 'not_cleaned')")
            elif entry.record.startswith("rework:"):
                if vals not in (("reworked",), ("no_rework",)):
                    raise Conflict("Invalid rework log value (expected 'reworked' or 'no_rework')")
        known[entry.record] = vals
    return known, records


class _StockCollector(cp_model.CpSolverSolutionCallback):
    def __init__(
        self,
        case: Case,
        direct_vars: dict[str, cp_model.IntVar],
        contam_vars: dict[str, cp_model.IntVar],
        cip_vars: dict[str, cp_model.IntVar],
        rework_vars: dict[str, cp_model.IntVar],
        runs_by_id: dict[str, object],
    ):
        super().__init__()
        self.case = case
        self.direct_vars = direct_vars
        self.contam_vars = contam_vars
        self.cip_vars = cip_vars
        self.rework_vars = rework_vars
        self.runs_by_id = runs_by_id
        self.results: list[tuple[dict[str, int | None], frozenset[str], dict[str, tuple[str, ...]], dict[str, str], dict[str, str]]] = []
        self.limit_exceeded = False

    def on_solution_callback(self):
        if len(self.results) >= MAX_HISTORIES:
            self.limit_exceeded = True
            self.StopSearch()
            return
        direct_ids = [run.id for run in self.case.runs if self.Value(self.direct_vars[run.id])]
        contam_ids = frozenset(run.id for run in self.case.runs if self.Value(self.contam_vars[run.id]))
        amounts = _canonical_amounts(self.case, direct_ids)
        answers: dict[str, tuple[str, ...]] = {
            "mixer": tuple(sorted(direct_ids)),
            "shift": tuple(sorted({self.runs_by_id[rid].shift for rid in direct_ids})),
        }
        cip_states: dict[str, str] = {}
        for e in self.case.cip_edges:
            state = "cleaned" if self.Value(self.cip_vars[e.edge_id]) == 1 else "not_cleaned"
            cip_states[e.edge_id] = state
            answers["cip:" + e.edge_id] = (state,)
        rework_states: dict[str, str] = {}
        for e in self.case.rework_edges:
            state = "reworked" if self.Value(self.rework_vars[e.edge_id]) == 1 else "no_rework"
            rework_states[e.edge_id] = state
            answers["rework:" + e.edge_id] = (state,)
        self.results.append((amounts, contam_ids, answers, cip_states, rework_states))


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


def _add_contamination_network(
    model: cp_model.CpModel,
    case: Case,
    known: dict[str, tuple[str, ...] | None],
    *,
    with_grams_var: bool = False,
):
    """Build direct_used, contaminated, CIP carryover, and rework propagation variables."""
    direct_used = {r.id: model.NewBoolVar(f"direct_{r.id}") for r in case.runs}
    contaminated = {r.id: model.NewBoolVar(f"contam_{r.id}") for r in case.runs}
    grams = {}

    for run in case.runs:
        if run.used is True:
            model.Add(direct_used[run.id] == 1)
        elif run.used is False:
            model.Add(direct_used[run.id] == 0)
        if with_grams_var and case.consumed_grams is not None:
            gv = model.NewIntVar(0, run.max_grams, f"g_{run.id}")
            model.Add(gv >= run.min_grams).OnlyEnforceIf(direct_used[run.id])
            model.Add(gv <= run.max_grams).OnlyEnforceIf(direct_used[run.id])
            model.Add(gv == 0).OnlyEnforceIf(direct_used[run.id].Not())
            grams[run.id] = gv

    if case.affected_count is not None:
        model.Add(sum(direct_used.values()) == case.affected_count)
    else:
        model.Add(sum(direct_used.values()) >= 1)

    if case.consumed_grams is not None:
        if with_grams_var:
            model.Add(sum(grams.values()) == case.consumed_grams)
        else:
            model.Add(sum(r.min_grams * direct_used[r.id] for r in case.runs) <= case.consumed_grams)
            model.Add(sum(r.max_grams * direct_used[r.id] for r in case.runs) >= case.consumed_grams)

    known_mixer = known.get("mixer")
    if known_mixer is not None:
        mixer_set = set(known_mixer)
        for run in case.runs:
            model.Add(direct_used[run.id] == (1 if run.id in mixer_set else 0))

    known_shift = known.get("shift")
    if known_shift is not None:
        shift_runs: dict[str, list[str]] = defaultdict(list)
        for run in case.runs:
            shift_runs[run.shift].append(run.id)
        shift_set = set(known_shift)
        for shift_name, run_ids in shift_runs.items():
            if shift_name in shift_set:
                model.Add(sum(direct_used[rid] for rid in run_ids) >= 1)
            else:
                for rid in run_ids:
                    model.Add(direct_used[rid] == 0)

    incoming: dict[str, list[cp_model.IntVar]] = defaultdict(list)
    cip_cleaned: dict[str, cp_model.IntVar] = {}
    for edge in case.cip_edges:
        cleaned = model.NewBoolVar(f"cip_clean_{edge.edge_id}")
        cip_cleaned[edge.edge_id] = cleaned
        ev_val = known.get("cip:" + edge.edge_id)
        if ev_val == ("cleaned",):
            model.Add(cleaned == 1)
        elif ev_val == ("not_cleaned",):
            model.Add(cleaned == 0)

        carry = model.NewBoolVar(f"carry_cip_{edge.edge_id}")
        u_contam = contaminated[edge.from_run_id]
        model.AddBoolAnd([u_contam, cleaned.Not()]).OnlyEnforceIf(carry)
        model.AddBoolOr([u_contam.Not(), cleaned, carry])
        incoming[edge.to_run_id].append(carry)

    rework_active: dict[str, cp_model.IntVar] = {}
    for edge in case.rework_edges:
        active = model.NewBoolVar(f"rw_active_{edge.edge_id}")
        rework_active[edge.edge_id] = active
        ev_val = known.get("rework:" + edge.edge_id)
        if ev_val == ("reworked",):
            model.Add(active == 1)
        elif ev_val == ("no_rework",):
            model.Add(active == 0)

        carry = model.NewBoolVar(f"carry_rw_{edge.edge_id}")
        u_contam = contaminated[edge.from_run_id]
        model.AddBoolAnd([u_contam, active]).OnlyEnforceIf(carry)
        model.AddBoolOr([u_contam.Not(), active.Not(), carry])
        incoming[edge.to_run_id].append(carry)

    for run in case.runs:
        sources = [direct_used[run.id], *incoming[run.id]]
        if len(sources) == 1:
            model.Add(contaminated[run.id] == direct_used[run.id])
        else:
            model.AddMaxEquality(contaminated[run.id], sources)

    return direct_used, contaminated, cip_cleaned, rework_active


def _solve_stock_cpsat(case: Case, known: dict[str, tuple[str, ...] | None]):
    runs_by_id = {r.id: r for r in case.runs}
    model = cp_model.CpModel()
    direct_used, contaminated, cip_cleaned, rework_active = _add_contamination_network(
        model, case, known, with_grams_var=False
    )

    solver = cp_model.CpSolver()
    solver.parameters.enumerate_all_solutions = True
    solver.parameters.num_search_workers = 1
    collector = _StockCollector(case, direct_used, contaminated, cip_cleaned, rework_active, runs_by_id)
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
    records, dispatch_records, _, _ = _all_record_ids(case)

    try:
        known, _ = _validate_known_evidence(case, evidence)
    except Conflict as exc:
        diag = diagnose_conflict_mus(case, evidence)
        raise Conflict(str(exc), diagnosis=diag) from exc

    for sid, candidates in sources.items():
        answer = known.get("dispatch:" + sid)
        if answer:
            sources[sid] = list(answer)

    try:
        stock = _solve_stock_cpsat(case, known)
        assignments = _solve_assignments_cpsat(case, sources, dispatch_records, len(stock))
    except Conflict as exc:
        diag = diagnose_conflict_mus(case, evidence)
        raise Conflict(str(exc), diagnosis=diag) from exc

    histories = []
    for amounts, contaminated, stock_answers, cip_states, rework_states in stock:
        for origins, dispatch_answers in assignments:
            exposed = frozenset(sid for sid, origin in origins.items() if origin in contaminated)
            histories.append(
                History(
                    amounts=amounts,
                    contaminated=contaminated,
                    origins=origins,
                    exposed=exposed,
                    answers=stock_answers | dispatch_answers,
                    cip_states=cip_states,
                    rework_states=rework_states,
                )
            )
    return histories, [record for record in records if record not in known]


def verify_shipment_reachability_cpsat(case: Case, evidence: list[Evidence]) -> dict[str, bool]:
    """Independent joint CP-SAT reachability check certifying zero false negatives (including CIP & rework)."""
    runs = {r.id: r for r in case.runs}
    sources = {s.id: s.candidates or list(runs) for s in case.shipments}
    known, _ = _validate_known_evidence(case, evidence)
    for sid, candidates in sources.items():
        answer = known.get("dispatch:" + sid)
        if answer:
            sources[sid] = list(answer)

    reachable: dict[str, bool] = {}
    for target in case.shipments:
        model = cp_model.CpModel()
        _, contaminated, _, _ = _add_contamination_network(model, case, known, with_grams_var=True)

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

        # Target shipment is affected iff assigned to a contaminated run (direct OR CIP/rework carryover).
        hit_vars = []
        for rid in sources[target.id]:
            hv = model.NewBoolVar(f"hit_{rid}")
            model.AddBoolAnd([contaminated[rid], assign[(target.id, rid)]]).OnlyEnforceIf(hv)
            hit_vars.append(hv)
        model.Add(sum(hit_vars) >= 1)

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = 2.0
        status = solver.Solve(model)
        # Zero-False-Negative invariant: only exclude on proven INFEASIBLE.
        reachable[target.id] = status != cp_model.INFEASIBLE
    return reachable


def diagnose_conflict_mus(
    case: Case,
    evidence: list[Evidence],
    proposed_record: Evidence | None = None,
) -> dict:
    """Compute a Minimal Unsatisfiable Core (MUS) using OR-Tools CP-SAT assumptions + deletion shrinking."""
    all_evidence = list(evidence) + ([proposed_record] if proposed_record is not None else [])
    runs_by_id = {r.id: r for r in case.runs}
    run_ids = set(runs_by_id)
    shift_runs: dict[str, list[str]] = defaultdict(list)
    for r in case.runs:
        shift_runs[r.shift].append(r.id)
    sources = {s.id: s.candidates or list(run_ids) for s in case.shipments}
    cip_ids = {e.edge_id for e in case.cip_edges}
    rework_ids = {e.edge_id for e in case.rework_edges}

    # Immediate structural check for non-existent identifiers in evidence.
    for idx, entry in enumerate(all_evidence):
        rec = entry.record
        vals = entry.values
        is_prop = proposed_record is not None and idx == len(all_evidence) - 1
        src_tag = "proposed_record" if is_prop else "recorded_evidence"
        invalid_msg = None
        if rec == "mixer" and vals and not set(vals) <= run_ids:
            invalid_msg = f"unknown run ID(s) {sorted(set(vals) - run_ids)}"
        elif rec == "shift" and vals and not set(vals) <= set(shift_runs):
            invalid_msg = f"unknown shift(s) {sorted(set(vals) - set(shift_runs))}"
        elif rec.startswith("dispatch:"):
            sid = rec[9:]
            if sid not in sources:
                invalid_msg = f"unknown shipment '{sid}'"
            elif vals and (len(vals) != 1 or vals[0] not in sources[sid]):
                invalid_msg = f"invalid origin {vals} for shipment {sid} (allowed: {sources[sid]})"
        elif rec.startswith("cip:"):
            eid = rec[4:]
            if eid not in cip_ids:
                invalid_msg = f"unknown CIP edge '{eid}'"
            elif vals and tuple(vals) not in (("cleaned",), ("not_cleaned",)):
                invalid_msg = f"invalid CIP value {vals}"
        elif rec.startswith("rework:"):
            eid = rec[7:]
            if eid not in rework_ids:
                invalid_msg = f"unknown rework edge '{eid}'"
            elif vals and tuple(vals) not in (("reworked",), ("no_rework",)):
                invalid_msg = f"invalid rework value {vals}"
        elif rec not in {"mixer", "shift"}:
            invalid_msg = f"unknown document key '{rec}'"

        if invalid_msg:
            lbl = record_label_for(case, rec)
            return {
                "status": "conflict",
                "is_minimal": True,
                "conflicting_items": [{
                    "id": f"ev:{rec}",
                    "kind": "evidence",
                    "label": lbl,
                    "asserted_value": ", ".join(vals) if vals else "unreadable",
                    "source": src_tag,
                    "record": rec,
                    "edge_id": rec.split(":", 1)[1] if ":" in rec else None,
                }],
                "explanation": f"{lbl} asserts {invalid_msg}, which is invalid for this case.",
                "recommended_action": "Re-verify this 1 document against the plant dispatch and run IDs.",
            }

    model = cp_model.CpModel()
    items: list[_AssumptionItem] = []

    def add_assumption(item_id: str, kind: str, label: str, val: str, source: str, record=None, edge_id=None):
        var = model.NewBoolVar(f"a_{len(items)}_{item_id}")
        items.append(_AssumptionItem(item_id, kind, label, val, source, var, record=record, edge_id=edge_id))
        return var

    direct_used = {r.id: model.NewBoolVar(f"direct_{r.id}") for r in case.runs}
    contaminated = {r.id: model.NewBoolVar(f"contam_{r.id}") for r in case.runs}
    grams = {}
    for r in case.runs:
        if case.consumed_grams is not None:
            gv = model.NewIntVar(0, r.max_grams, f"g_{r.id}")
            model.Add(gv >= r.min_grams).OnlyEnforceIf(direct_used[r.id])
            model.Add(gv <= r.max_grams).OnlyEnforceIf(direct_used[r.id])
            model.Add(gv == 0).OnlyEnforceIf(direct_used[r.id].Not())
            grams[r.id] = gv

    # Physical constraint groups
    if case.affected_count is not None:
        a_cnt = add_assumption(
            "phys:affected_count", "physics", "Affected direct run count",
            f"exactly {case.affected_count} run(s)", "case_definition"
        )
        model.Add(sum(direct_used.values()) == case.affected_count).OnlyEnforceIf(a_cnt)
    else:
        a_cnt = add_assumption(
            "phys:direct_run_exists", "physics", "At least one direct run",
            ">= 1 run", "case_definition"
        )
        model.Add(sum(direct_used.values()) >= 1).OnlyEnforceIf(a_cnt)

    if case.consumed_grams is not None:
        a_mass = add_assumption(
            "phys:mass_balance", "physics", "Ingredient mass balance",
            f"{case.consumed_grams} g consumed", "case_definition"
        )
        model.Add(sum(grams.values()) == case.consumed_grams).OnlyEnforceIf(a_mass)

    for r in case.runs:
        if r.used is True:
            a_u = add_assumption(
                f"phys:run_used_{r.id}", "physics", f"Fixed run flag ({r.id})",
                "used=True", "case_definition"
            )
            model.Add(direct_used[r.id] == 1).OnlyEnforceIf(a_u)
        elif r.used is False:
            a_u = add_assumption(
                f"phys:run_used_{r.id}", "physics", f"Fixed run flag ({r.id})",
                "used=False", "case_definition"
            )
            model.Add(direct_used[r.id] == 0).OnlyEnforceIf(a_u)

    # CIP & Rework propagation assumptions
    incoming: dict[str, list[cp_model.IntVar]] = defaultdict(list)
    cip_cleaned: dict[str, cp_model.IntVar] = {}
    for edge in case.cip_edges:
        cleaned = model.NewBoolVar(f"cip_clean_{edge.edge_id}")
        cip_cleaned[edge.edge_id] = cleaned
        carry = model.NewBoolVar(f"carry_cip_{edge.edge_id}")
        a_cip_prop = add_assumption(
            f"phys:cip_prop_{edge.edge_id}", "physics",
            f"CIP propagation ({edge.from_run_id} → {edge.to_run_id})",
            f"{edge.mixer_id} uncleaned residue carries forward", "physics_model",
            edge_id=edge.edge_id,
        )
        u_c = contaminated[edge.from_run_id]
        model.AddBoolAnd([u_c, cleaned.Not()]).OnlyEnforceIf([a_cip_prop, carry])
        model.AddBoolOr([a_cip_prop.Not(), u_c.Not(), cleaned, carry])
        incoming[edge.to_run_id].append(carry)

    rework_active: dict[str, cp_model.IntVar] = {}
    for edge in case.rework_edges:
        active = model.NewBoolVar(f"rw_active_{edge.edge_id}")
        rework_active[edge.edge_id] = active
        carry = model.NewBoolVar(f"carry_rw_{edge.edge_id}")
        a_rw_prop = add_assumption(
            f"phys:rework_prop_{edge.edge_id}", "physics",
            f"Rework propagation ({edge.from_run_id} → {edge.to_run_id})",
            "active rework carries contamination", "physics_model",
            edge_id=edge.edge_id,
        )
        u_c = contaminated[edge.from_run_id]
        model.AddBoolAnd([u_c, active]).OnlyEnforceIf([a_rw_prop, carry])
        model.AddBoolOr([a_rw_prop.Not(), u_c.Not(), active.Not(), carry])
        incoming[edge.to_run_id].append(carry)

    for r in case.runs:
        srcs = [direct_used[r.id], *incoming[r.id]]
        a_eq = add_assumption(
            f"phys:contam_{r.id}", "physics", f"Contamination status ({r.id})",
            "direct or carryover/rework", "physics_model"
        )
        for src in srcs:
            model.AddBoolOr([a_eq.Not(), src.Not(), contaminated[r.id]])
        model.AddBoolOr([a_eq.Not(), contaminated[r.id].Not(), *srcs])

    # Dispatch assignment & equipment capacity constraints
    assign: dict[tuple[str, str], cp_model.IntVar] = {}
    for s in case.shipments:
        vars_s = []
        for rid in sources[s.id]:
            v = model.NewBoolVar(f"assign_{s.id}_{rid}")
            assign[(s.id, rid)] = v
            vars_s.append(v)
        a_ship = add_assumption(
            f"phys:assign_{s.id}", "physics", f"Shipment exact-assignment ({s.id})",
            f"exactly one run from {sources[s.id]}", "case_definition"
        )
        model.Add(sum(vars_s) == 1).OnlyEnforceIf(a_ship)

    for r in case.runs:
        if r.capacity is not None:
            terms = [s.packets * assign[(s.id, r.id)] for s in case.shipments if r.id in sources[s.id]]
            if terms:
                a_cap = add_assumption(
                    f"phys:capacity_{r.id}", "physics", f"Run capacity ({r.id})",
                    f"<= {r.capacity} packets", "case_definition"
                )
                model.Add(sum(terms) <= r.capacity).OnlyEnforceIf(a_cap)

    # Evidence assertions (keep duplicates distinct so contradictory resubmissions appear in MUS)
    for idx, entry in enumerate(all_evidence):
        if entry.values is None:
            continue
        rec = entry.record
        vals = sorted(entry.values)
        is_prop = proposed_record is not None and idx == len(all_evidence) - 1
        src_tag = "proposed_record" if is_prop else "paperwork_or_manual"
        lbl = record_label_for(case, rec)
        suffix = "_proposed" if is_prop else f"_{idx}"
        edge_id = rec.split(":", 1)[1] if rec.startswith(("cip:", "rework:")) else None

        a_ev = add_assumption(
            f"ev:{rec}{suffix}", "evidence", lbl, ", ".join(vals), src_tag, record=rec, edge_id=edge_id
        )
        if rec == "mixer":
            m_set = set(vals)
            for r in case.runs:
                model.Add(direct_used[r.id] == (1 if r.id in m_set else 0)).OnlyEnforceIf(a_ev)
        elif rec == "shift":
            s_set = set(vals)
            for sh, rids in shift_runs.items():
                if sh in s_set:
                    model.Add(sum(direct_used[rid] for rid in rids) >= 1).OnlyEnforceIf(a_ev)
                else:
                    for rid in rids:
                        model.Add(direct_used[rid] == 0).OnlyEnforceIf(a_ev)
        elif rec.startswith("dispatch:"):
            sid = rec[9:]
            chosen_rid = vals[0]
            model.Add(assign[(sid, chosen_rid)] == 1).OnlyEnforceIf(a_ev)
        elif rec.startswith("cip:"):
            eid = rec[4:]
            model.Add(cip_cleaned[eid] == (1 if vals[0] == "cleaned" else 0)).OnlyEnforceIf(a_ev)
        elif rec.startswith("rework:"):
            eid = rec[7:]
            model.Add(rework_active[eid] == (1 if vals[0] == "reworked" else 0)).OnlyEnforceIf(a_ev)

    model.AddAssumptions([it.var for it in items])
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 1.0
    solver.parameters.num_search_workers = 1
    status = solver.Solve(model)

    if status != cp_model.INFEASIBLE:
        return {
            "status": "feasible" if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else "unknown",
            "is_minimal": True,
            "conflicting_items": [],
            "explanation": "All provided records and physical constraints are mutually consistent.",
            "recommended_action": "No conflict detected.",
        }

    sufficient = set(solver.SufficientAssumptionsForInfeasibility())
    core = [it for it in items if it.var.Index() in sufficient]
    if not core:
        core = list(items)

    # Deletion-based MUS shrinking
    is_minimal = True
    for candidate in list(core):
        if len(core) <= 1:
            break
        trial = [it for it in core if it is not candidate]
        model.ClearAssumptions()
        model.AddAssumptions([it.var for it in trial])
        shrink_solver = cp_model.CpSolver()
        shrink_solver.parameters.max_time_in_seconds = 0.5
        shrink_solver.parameters.num_search_workers = 1
        s_status = shrink_solver.Solve(model)
        if s_status == cp_model.INFEASIBLE:
            core = trial
        elif s_status == cp_model.UNKNOWN:
            is_minimal = False
            break

    # Prefer surfacing evidence + key physics cleanly
    conflicting_items = [
        {
            "id": it.id,
            "kind": it.kind,
            "label": it.label,
            "asserted_value": it.asserted_value,
            "source": it.source,
            **({"record": it.record} if it.record else {}),
            **({"edge_id": it.edge_id} if it.edge_id else {}),
        }
        for it in core
    ]
    names = [f"{it['label']} ({it['asserted_value']})" for it in conflicting_items]
    explanation = (
        f"Minimal conflict of {len(conflicting_items)} constraint(s): "
        + " cannot hold simultaneously with ".join(names) + "."
        if len(names) > 1
        else f"Constraint {names[0]} is infeasible on its own under the case model."
    )
    return {
        "status": "conflict",
        "is_minimal": is_minimal,
        "conflicting_items": conflicting_items,
        "explanation": explanation,
        "recommended_action": f"Re-verify these {len(conflicting_items)} record(s)/constraint(s) physically before clearing any shipments.",
    }


def _build_flow_graph(case: Case, history: History) -> dict:
    runs_by_id = {r.id: r for r in case.runs}
    shipments_by_id = {s.id: s for s in case.shipments}
    run_nodes = [
        {
            "id": rid,
            "shift": runs_by_id[rid].shift,
            "finished_lot": runs_by_id[rid].lot,
            "mixer_id": runs_by_id[rid].mixer_id,
            "grams": history.amounts.get(rid),
            "direct_used": rid in history.amounts,
            "contaminated": rid in history.contaminated,
        }
        for rid in sorted(history.contaminated)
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
        "cip_states": history.cip_states,
        "rework_states": history.rework_states,
    }


def _compute_financial_impact(case: Case, distribution: list[dict], cleared_shipments: list[dict]) -> dict:
    total_value = 0.0
    confirmed_risk = 0.0
    possible_risk = 0.0

    for item in distribution:
        unit = float(item.get("unit_price_inr") or case.packet_value_inr)
        val = round(item["packets"] * unit, 2)
        item["unit_price_inr"] = unit
        item["shipment_value_inr"] = val
        total_value += val
        if item["exposure"] == "confirmed":
            confirmed_risk += val
        else:
            possible_risk += val

    for item in cleared_shipments:
        unit = float(item.get("unit_price_inr") or case.packet_value_inr)
        val = round(item["packets"] * unit, 2)
        item["unit_price_inr"] = unit
        item["shipment_value_inr"] = val
        total_value += val

    total_value = round(total_value, 2)
    confirmed_risk = round(confirmed_risk, 2)
    possible_risk = round(possible_risk, 2)
    at_risk = round(confirmed_risk + possible_risk, 2)
    spared = round(total_value - at_risk, 2)
    spared_pct = round(100.0 * spared / total_value, 1) if total_value > 0 else 0.0

    return {
        "packet_value_inr": float(case.packet_value_inr),
        "total_value_inr": total_value,
        "confirmed_risk_inr": confirmed_risk,
        "possible_risk_inr": possible_risk,
        "at_risk_inr": at_risk,
        "spared_value_inr": spared,
        "spared_pct": spared_pct,
    }


def _compute_parallel_plan(
    case: Case,
    histories: list[History],
    ranking: list[dict],
    weights: dict[str, int],
    total: int,
    mode: str,
    staff_count: int,
) -> dict | None:
    if staff_count <= 1 or not ranking:
        return None

    all_records = [r["record"] for r in ranking]
    if len(all_records) > 12:
        candidates = all_records[:10]
        exact = False
        strategy = "pruned_top_k"
    else:
        candidates = all_records
        exact = True
        strategy = "exact_signature_grouping"

    max_k = min(staff_count, len(candidates))
    unreadable_set = set(case.possibly_unreadable)
    ret_times = {r: retrieval_time_for(case, r) for r in candidates}
    labels = {r: record_label_for(case, r) for r in candidates}

    bundles = []
    for k in range(1, max_k + 1):
        for bundle in combinations(candidates, k):
            groups: dict[tuple, set[str]] = defaultdict(set)
            for h in histories:
                per_rec = [
                    (h.answers[r], None) if r in unreadable_set else (h.answers[r],)
                    for r in bundle
                ]
                for sig in product(*per_rec):
                    groups[sig].update(h.exposed)
            worst_packets = max(
                (sum(weights[sid] for sid in exposed_union) for exposed_union in groups.values()),
                default=total,
            )
            reduction = total - worst_packets
            wall_clock_min = round(max(ret_times[r] for r in bundle), 2)
            sequential_min = round(sum(ret_times[r] for r in bundle), 2)
            pkts_per_wall_min = round(reduction / wall_clock_min, 2) if wall_clock_min > 0 else 0.0
            bundles.append({
                "bundle": bundle,
                "worst_case_packets": worst_packets,
                "guaranteed_reduction_packets": reduction,
                "wall_clock_min": wall_clock_min,
                "sequential_min": sequential_min,
                "time_saved_vs_sequential_min": round(sequential_min - wall_clock_min, 2),
                "pkts_per_wall_min": pkts_per_wall_min,
            })

    if mode == "worst_packets":
        bundles.sort(key=lambda b: (b["worst_case_packets"], b["wall_clock_min"], len(b["bundle"])))
    else:
        bundles.sort(key=lambda b: (-b["pkts_per_wall_min"], b["worst_case_packets"], b["wall_clock_min"], len(b["bundle"])))

    best = bundles[0]
    assignments = [
        {
            "staff": f"Staff {i + 1}",
            "record": rec,
            "label": labels[rec],
            "retrieval_time_min": ret_times[rec],
        }
        for i, rec in enumerate(best["bundle"])
    ]
    return {
        "staff_count": staff_count,
        "exact": exact,
        "search_strategy": strategy,
        "assignments": assignments,
        "wall_clock_min": best["wall_clock_min"],
        "sequential_min": best["sequential_min"],
        "time_saved_vs_sequential_min": best["time_saved_vs_sequential_min"],
        "worst_case_packets": best["worst_case_packets"],
        "guaranteed_reduction_packets": best["guaranteed_reduction_packets"],
        "pkts_per_wall_min": best["pkts_per_wall_min"],
        "top_bundles": [
            {
                "records": list(b["bundle"]),
                "worst_case_packets": b["worst_case_packets"],
                "guaranteed_reduction_packets": b["guaranteed_reduction_packets"],
                "wall_clock_min": b["wall_clock_min"],
                "pkts_per_wall_min": b["pkts_per_wall_min"],
            }
            for b in bundles[:3]
        ],
    }


def analyze_timed(
    case: Case,
    evidence: list[Evidence],
    offset: int = 0,
    rank_by: str | None = None,
    staff_count: int = 1,
):
    t0 = time.perf_counter()
    result = analyze(case, evidence, offset=offset, rank_by=rank_by, staff_count=staff_count)
    return result, round((time.perf_counter() - t0) * 1000, 2)


def analyze(
    case: Case,
    evidence: list[Evidence],
    offset: int = 0,
    rank_by: str | None = None,
    staff_count: int = 1,
):
    if staff_count < 1 or staff_count > 3:
        raise ValueError("staff_count must be between 1 and 3")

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
        return sum(weights[sid] for sid in set().union(*(h.exposed for h in group)))

    ranking = []
    plan = []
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

    financial_impact = _compute_financial_impact(case, distribution, cleared_shipments)
    parallel_plan = _compute_parallel_plan(case, histories, ranking, weights, total, mode, staff_count)

    return {
        "solver_engine": "OR-Tools CP-SAT",
        "rank_mode": mode,
        "staff_count": staff_count,
        "history_count": len(histories),
        "packets_in_scope": total,
        "total_packets": total_all_packets,
        "packets_spared": total_all_packets - total,
        "financial_impact": financial_impact,
        "distribution": distribution,
        "cleared_shipments": cleared_shipments,
        "histories": [h.witness() for h in (first, second) if h],
        "competing_histories": competing_histories,
        "ranking": ranking,
        "ranked_records": ranking,
        "parallel_plan": parallel_plan,
        "two_step_plan": plan[0] if plan else None,
        "planning_limited": not can_plan,
    }
