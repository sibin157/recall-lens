from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Quantity = Annotated[int, Field(ge=1, le=1_000_000_000)]
RetrievalMinutes = Annotated[float, Field(gt=0, le=10080)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Run(Input):
    id: Label
    shift: Label
    lot: Label
    mixer_id: Label | None = None
    packets_produced: Quantity | None = None
    ingredient_kg: float | None = Field(default=None, gt=0, le=1_000_000)
    capacity: Quantity | None = None
    min_grams: Quantity = 1
    max_grams: Quantity = 1_000_000_000
    used: bool | None = None

    @model_validator(mode="after")
    def check_range(self):
        if self.min_grams > self.max_grams:
            raise ValueError("min_grams cannot exceed max_grams")
        return self


class Shipment(Input):
    id: Label
    destination: Label
    packets: Quantity
    # An unknown origin can be any run in the case.
    candidates: list[Label] | None = Field(default=None, min_length=1, max_length=16)
    recipient: Label | None = None
    address: Label | None = None
    phone: Label | None = None
    account_type: Label | None = None
    dispatch_date: Label | None = None


class Case(Input):
    ingredient: Label
    lot: Label
    runs: list[Run] = Field(min_length=1, max_length=16)
    shipments: list[Shipment] = Field(min_length=1, max_length=64)
    affected_count: int | None = Field(default=None, ge=1, le=16)
    consumed_grams: Quantity | None = None
    possibly_unreadable: list[Label] = Field(default_factory=list, max_length=66)
    retrieval_times: dict[str, RetrievalMinutes] = Field(default_factory=dict)
    record_labels: dict[str, Label] = Field(default_factory=dict)
    rank_mode: Literal["priority", "worst_packets"] = "priority"
    title: Label | None = None
    factory: Label | None = None
    scenario_id: Label | None = None

    @model_validator(mode="after")
    def check_links(self):
        ids = {run.id for run in self.runs}
        if len(ids) != len(self.runs) or len({s.id for s in self.shipments}) != len(self.shipments):
            raise ValueError("Run IDs and shipment IDs must be unique within their lists")
        if self.affected_count and self.affected_count > len(ids):
            raise ValueError("affected_count exceeds the number of runs")
        if self.affected_count is None and self.consumed_grams is None:
            raise ValueError("Provide affected_count or consumed_grams")
        records = {"mixer", "shift"}
        for shipment in self.shipments:
            candidates = shipment.candidates or list(ids)
            if len(set(candidates)) != len(candidates) or not set(candidates) <= ids:
                raise ValueError(f"Invalid or duplicate source run for shipment {shipment.id}")
            if len(candidates) > 1:
                records.add("dispatch:" + shipment.id)
        if not set(self.possibly_unreadable) <= records:
            raise ValueError("Unknown record in possibly_unreadable")
        all_dispatch_records = records | {"dispatch:" + s.id for s in self.shipments}
        if not set(self.retrieval_times) <= all_dispatch_records:
            raise ValueError("Unknown record in retrieval_times")
        if not set(self.record_labels) <= all_dispatch_records:
            raise ValueError("Unknown record in record_labels")
        return self


class Revision(Input):
    revision: int = Field(ge=0)


class Evidence(Revision):
    record: str = Field(min_length=1, max_length=109)
    # Null records an unreadable document without eliminating any history.
    values: list[Label] | None = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def check_values(self):
        if self.values and len(set(self.values)) != len(self.values):
            raise ValueError("Duplicate record values")
        return self
