"""Load the preregistered, typed synthetic scenarios."""

from copy import deepcopy
from dataclasses import dataclass

import yaml

from app.config import ROOT
from app.spec import Spec, parse_spec

SCENARIOS_DIR = ROOT / "evals/scenarios"
PILOT_CASES = ("d01_checkout", "d02_legacy_drift", "d03_blank", "d04_v2_bad_insert")
CUT_CASES = ("h06_width_blank", "h07_v2_bad_update")


def read_yaml(name):
    return yaml.safe_load((SCENARIOS_DIR / name).read_text())


@dataclass(frozen=True)
class Case:
    id: str
    split: str
    group: str
    spec: Spec
    historical_prefix: tuple
    samples: tuple


def cases():
    all_cases = {}
    for split, definitions in read_yaml("cases.yaml").items():
        for case_id, raw in definitions.items():
            base = parse_spec((SCENARIOS_DIR / raw["declaration"]).read_text()).model_dump()
            base.update(deepcopy(raw.get("change", {})))
            for writer in ("v1", "v2"):
                base["writers"][writer].update(raw.get(writer, {}))
            case = Case(case_id, split, raw["group"], Spec.model_validate(base),
                        tuple(raw.get("historic_prefix", ())), tuple(raw.get("samples", ())))
            all_cases[case_id] = case
    return all_cases

