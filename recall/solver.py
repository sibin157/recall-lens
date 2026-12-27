from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations

from .models import Case, Evidence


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
        return {"affected_runs": self.amounts, "origins": self.origins,
                "exposed_shipments": sorted(self.exposed)}


def allocations(case: Case):
    """Yield one feasible allocation per affected set, without counting grams as routes."""
    required = [r for r in case.runs if r.used is True]
    optional = [r for r in case.runs if r.used is None]
    sizes = [case.affected_count] if case.affected_count else range(1, len(case.runs) + 1)
    for size in sizes:
        if not 0 <= size - len(required) <= len(optional):
            continue
        for chosen in combinations(optional, size - len(required)):
            runs = required + list(chosen)
            if case.consumed_grams is None:
                yield {r.id: None for r in runs}
                continue
            remaining = case.consumed_grams - sum(r.min_grams for r in runs)
            if remaining < 0 or remaining > sum(r.max_grams - r.min_grams for r in runs):
                continue
            amounts = {}
            for run in runs:
                extra = min(remaining, run.max_grams - run.min_grams)
                amounts[run.id] = run.min_grams + extra
                remaining -= extra
            yield amounts


def enumerate_histories(case: Case, evidence: list[Evidence]):
    runs = {r.id: r for r in case.runs}
    sources = {s.id: s.candidates or list(runs) for s in case.shipments}
    records = ["mixer", "shift"] + [
        "dispatch:" + sid for sid, ids in sources.items() if len(ids) > 1
    ]
    known = {}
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

    # Stock use and shipment capacity are independent constraints. Solve each
    # once, then combine the feasible assignments instead of repeating a search.
    stock = []
    for amounts in allocations(case):
        answers = {
            "mixer": tuple(sorted(amounts)),
            "shift": tuple(sorted({runs[rid].shift for rid in amounts})),
        }
        if any(known.get(key) and known[key] != value for key, value in answers.items()):
            continue
        stock.append((amounts, answers))
        if len(stock) > 50_000:
            raise SearchLimit("Too many affected run combinations. Add verified constraints before retrying.")
    if not stock:
        raise Conflict("No route satisfies the stock and record constraints")

    shipments = sorted(case.shipments, key=lambda s: (len(sources[s.id]), -s.packets))
    available = {r.id: r.capacity for r in case.runs}
    origins = {}
    assignments = []
    nodes = 0

    def assign(index):
        nonlocal nodes
        nodes += 1
        if nodes > 300_000:
            raise SearchLimit("Too many possible routes. Add verified constraints before retrying.")
        if index == len(shipments):
            if (len(assignments) + 1) * len(stock) > 50_000:
                raise SearchLimit("Too many possible routes. Add verified constraints before retrying.")
            answers = {record: (origins[record[9:]],) for record in records[2:]}
            assignments.append((origins.copy(), answers))
            return
        shipment = shipments[index]
        for origin in sources[shipment.id]:
            capacity = available[origin]
            if capacity is not None and capacity < shipment.packets:
                continue
            if capacity is not None:
                available[origin] -= shipment.packets
            origins[shipment.id] = origin
            assign(index + 1)
            available[origin] = capacity

    assign(0)
    if not assignments:
        raise Conflict("No route satisfies the stock, capacity and record constraints")
    histories = []
    for amounts, stock_answers in stock:
        for origins, dispatch_answers in assignments:
            exposed = frozenset(sid for sid, origin in origins.items() if origin in amounts)
            histories.append(History(amounts, origins, exposed, stock_answers | dispatch_answers))
    return histories, [record for record in records if record not in known]


def analyze(case: Case, evidence: list[Evidence], offset: int = 0):
    histories, records = enumerate_histories(case, evidence)
    weights = {s.id: s.packets for s in case.shipments}
    scope = set().union(*(h.exposed for h in histories))
    total = sum(weights[sid] for sid in scope)
    distribution = []
    for shipment in case.shipments:
        sid = shipment.id
        if sid not in scope:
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
        ranking.append({"record": record, "worst_packets": worst,
                        "guaranteed_reduction": total - worst, "outcomes": outcomes})
        if branches:
            plan.append({"first_record": record, "branches": branches,
                         "worst_packets": max(b["worst_packets"] for b in branches)})
    ranking.sort(key=lambda item: item["worst_packets"])
    plan.sort(key=lambda item: item["worst_packets"])
    first = histories[offset % len(histories)]
    second = next((h for h in histories if h.exposed != first.exposed), None)
    if second is None and len(histories) > 1:
        second = histories[(offset + 1) % len(histories)]
    return {
        "history_count": len(histories), "packets_in_scope": total,
        "distribution": distribution,
        "histories": [h.witness() for h in (first, second) if h],
        "ranking": ranking,
        "two_step_plan": plan[0] if plan else None,
        "planning_limited": not can_plan,
    }
