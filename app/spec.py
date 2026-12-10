"""Bounded YAML declarations and the supported migration family."""

import argparse
import json
import sys
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .errors import Problem, Redactor
from .identity import digest

MAX_SPEC_BYTES = 12000
NAME = Annotated[str, StringConstraints(min_length=1, max_length=48, pattern=r"^[a-z][a-z_0-9]*$")]
TRANSFORMS = ("lower_trim", "nfkc_lower_trim", "null_if_blank", "reject_non_ascii", "nfkc_null_if_blank")
INVARIANTS = ("not_null", "derived_equals", "row_count_preserved", "unique")
CONDITIONS = ("baseline", "null_source", "whitespace", "ascii_collision", "long")
WRITERS = ("v1", "v2")
OPERATIONS = ("insert", "update")
BEHAVIORS = {
    "v1": {"insert": ("reference_only",), "update": ("reference_only", "touch_status")},
    "v2": {"insert": ("derive", "wrong_derived", "reference_only"),
           "update": ("derive", "wrong_derived", "reference_only", "touch_status")},
}


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class Writer(StrictModel):
    insert: NAME
    update: NAME


class Writers(StrictModel):
    v1: Writer
    v2: Writer


class Spec(StrictModel):
    change: NAME = "add_derived_required_column"
    table: NAME = "orders"
    column: NAME = "normalized_reference"
    source: NAME = "reference"
    transform: NAME = "lower_trim"
    invariants: list[NAME] = Field(min_length=3, max_length=4)
    conditions: list[NAME] = Field(default_factory=lambda: ["baseline"], max_length=5, min_length=1)
    writers: Writers
    writer_inputs: list[Annotated[str, StringConstraints(max_length=160)] | None] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def required_fields(self):
        if len(set(self.invariants)) != len(self.invariants):
            raise ValueError("Invariants must be distinct")
        if len(set(self.conditions)) != len(self.conditions) or "baseline" not in self.conditions:
            raise ValueError("Conditions must be distinct and include baseline")
        return self

    @property
    def spec_hash(self):
        return digest({
            **self.model_dump(exclude={"writers", "notes", "invariants", "conditions"}),
            "invariants": sorted(self.invariants), "conditions": sorted(self.conditions),
        })

    def contract_hash(self, writer):
        return digest(getattr(self.writers, writer).model_dump())

    def behavior(self, writer, operation):
        return getattr(getattr(self.writers, writer), operation)

    def unsupported(self):
        fixed = {"change": "add_derived_required_column", "table": "orders",
                 "column": "normalized_reference", "source": "reference"}
        reasons = [f"{field} allows {expected}" for field, expected in fixed.items()
                   if getattr(self, field) != expected]
        if self.transform not in TRANSFORMS:
            reasons.append("transform is outside the allowlist")
        if not set(INVARIANTS[:3]) <= set(self.invariants) <= set(INVARIANTS):
            reasons.append("invariants must include not_null, derived_equals and row_count_preserved")
        if set(self.conditions) - set(CONDITIONS):
            reasons.append("conditions contain an unknown condition")
        for writer in WRITERS:
            for op in OPERATIONS:
                if self.behavior(writer, op) not in BEHAVIORS[writer][op]:
                    reasons.append(f"writers.{writer}.{op} is outside the allowlist")
        return reasons


class DeclarationLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key, value in node.value:
            name = self.construct_object(key, deep=deep)
            if not isinstance(name, str) or name in result:
                raise yaml.constructor.ConstructorError(None, None, "keys must be unique strings", key.start_mark)
            result[name] = self.construct_object(value, deep=deep)
        return result


def parse_spec(source: str):
    if len(source.encode()) > MAX_SPEC_BYTES:
        raise Problem("invalid_spec", f"A declaration may contain at most {MAX_SPEC_BYTES} UTF-8 bytes.",
                      "Use a smaller declaration.", status=422)
    try:
        depth = 0
        for index, event in enumerate(yaml.parse(source, Loader=yaml.SafeLoader)):
            if isinstance(event, (yaml.AliasEvent,)) or getattr(event, "anchor", None) or index > 300:
                raise yaml.YAMLError("Aliases, anchors and oversized declarations are unavailable")
            if isinstance(event, (yaml.SequenceStartEvent, yaml.MappingStartEvent)):
                depth += 1
            if isinstance(event, (yaml.SequenceEndEvent, yaml.MappingEndEvent)):
                depth -= 1
            if depth > 8:
                raise yaml.YAMLError("Declaration nesting exceeds eight levels")
        data = yaml.load(source, Loader=DeclarationLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        mark = getattr(exc, "problem_mark", None)
        at = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise Problem("invalid_spec", f"YAML could not be parsed{at}.",
                      "Use the keys and values shown in the demo declaration.", status=422) from None
    try:
        return Spec.model_validate(data)
    except ValidationError as exc:
        fields = [{"field": ".".join(str(p) for p in e["loc"][:4]) or "YAML",
                   "problem": e["type"]} for e in exc.errors()[:15]]
        raise Problem("invalid_spec", "Some declaration fields have an invalid shape.",
                      "Correct the marked fields and resubmit.", status=422,
                      context={"fields": fields}) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("schema")
    validate = sub.add_parser("validate")
    validate.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.cmd == "schema":
        print(json.dumps(Spec.model_json_schema(), indent=2))
        return 0
    try:
        spec = parse_spec(args.path.read_text())
        if reasons := spec.unsupported():
            print(json.dumps({"verdict": "unsupported", "fields": reasons}))
            return 0
        print(json.dumps({"verdict": "supported", "spec_hash": spec.spec_hash}))
        return 0
    except Problem as exc:
        print(json.dumps(Redactor()(exc.envelope())), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

