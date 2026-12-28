"""Compare Kurukuru's user-data check with cloud-init's own, document by document.

    PYTHONPATH=backend python3 tools/compare_cloud_config_check.py [COUNT] [SEED]

Run it on an Ubuntu machine, with the system Python: it needs the installed
``cloudinit`` package. It exits 1 if the two ever disagree about whether a
document has a mistake, or about which top-level settings have one.

Documents are cloud-init's own examples and COUNT more made from its rules,
about half of them broken on purpose. Run it after changing
``user_data_check.py`` or refreshing ``cloud_config_rules.json``.
"""

from __future__ import annotations

import copy
import glob
import random
import sys
from collections import Counter

import yaml
from cloudinit.config import schema as theirs

from kurukuru import user_data_check as ours

RULES = ours._rules()["schema"]
JUNK = [None, True, False, 0, 1, -1, 3.5, "", "x", "yes", [], {}, ["x"], [1], [None],
        {"x": 1}, {"name": "x"}, [["a", "b"]], [{"a": "b"}], b"x", "2027-01-31"]
STRINGS = ["x", "a b", "10G", "+5", "now", "a:b", "/etc/x", "0644", "2027-01-31", "auto"]


def make(rule, rng, depth=0):
    """A value that mostly follows ``rule``."""
    if "$ref" in rule:
        return make(RULES["$defs"][rule["$ref"][len("#/$defs/"):]], rng, depth)
    if "enum" in rule and isinstance(rule["enum"], list):
        return rng.choice(rule["enum"])
    for combined in ("oneOf", "anyOf"):
        if combined in rule and rng.random() < 0.9:
            return make({**{k: v for k, v in rule.items() if k != combined},
                         **rng.choice(rule[combined])}, rng, depth)
    kind = rule.get("type", "object" if "properties" in rule else "string")
    if isinstance(kind, list):
        kind = rng.choice(kind)
    if kind == "object":
        value = {}
        names = list(rule.get("properties", {}))
        wanted = set(rule.get("required", [])) | set(rng.sample(names, min(len(names), rng.randint(0, 3))))
        for name in sorted(wanted):
            value[name] = make(rule.get("properties", {}).get(name, {}), rng, depth + 1)
        for inner in rule.get("patternProperties", {}).values():
            value[rng.choice(["a", "b1"])] = make(inner, rng, depth + 1)
        if isinstance(rule.get("additionalProperties"), dict):
            value["extra"] = make(rule["additionalProperties"], rng, depth + 1)
        return value
    if kind == "array":
        few = rule.get("minItems", 0)
        return [make(rule.get("items", {}), rng, depth + 1)
                for _ in range(rng.randint(few, few + 2))]
    return {"integer": rng.randint(0, 9), "number": 1.5, "boolean": rng.random() < 0.5,
            "null": None}.get(kind, rng.choice(STRINGS))


def spoil(value, rng):
    """Change one thing somewhere inside ``value``."""
    if isinstance(value, dict) and value and rng.random() < 0.75:
        key = rng.choice(list(value))
        what = rng.random()
        if what < 0.15:
            del value[key]
        elif what < 0.35:
            value[str(key) + "z"] = value.pop(key)
        else:
            value[key] = spoil(value[key], rng)
        return value
    if isinstance(value, list) and value and rng.random() < 0.75:
        index = rng.randrange(len(value))
        if rng.random() < 0.2:
            value.append(copy.deepcopy(value[index]))
        else:
            value[index] = spoil(value[index], rng)
        return value
    return copy.deepcopy(rng.choice(JUNK))


def their_answer(validator, config):
    keys = set()
    for error in validator.iter_errors(config):
        if isinstance(error, theirs.SchemaDeprecationError):
            continue
        if error.path:
            keys.add(error.path[0])
        else:
            keys.update(k for k in config if f"'{k}'" in error.message)
    return keys


def our_answer(config):
    return {(f.path[0] if f.path else f.key)
            for f in ours._Checker(RULES).check(config, RULES, ())}


def main(count: int, seed: int) -> int:
    schema = theirs.get_schema(theirs.SchemaType.CLOUD_CONFIG)
    cls, formats = theirs.get_jsonschema_validator()
    validator = cls(schema, format_checker=formats())
    rng = random.Random(seed)

    documents = []
    for name in sorted(glob.glob("/usr/share/doc/cloud-init/examples/**/*.txt", recursive=True)):
        try:
            config = yaml.safe_load(open(name, encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if isinstance(config, dict):
            documents.append((name.rsplit("/", 1)[1], config))
    examples = len(documents)
    names = list(RULES["properties"])
    owners = {n: d["properties"][n] for d in RULES["$defs"].values()
              for n in d.get("properties", {}) if n in names and d.get("type") == "object"}
    for number in range(count):
        config = {n: make(owners.get(n, {}), rng) for n in rng.sample(names, rng.randint(1, 3))}
        if rng.random() < 0.6:
            config = spoil(config, rng)
        if isinstance(config, dict):
            documents.append((f"made {number}", config))

    tally, wrong = Counter(), 0
    for name, config in documents:
        try:
            a = their_answer(validator, config)
        except TypeError:  # cloud-init's checker stops on binary where it has a pattern
            tally["cloud-init could not check"] += 1
            continue
        b = our_answer(config)
        tally["with a mistake" if a else "clean"] += 1
        if a != b:
            wrong += 1
            if wrong <= 10:
                print(f"DISAGREE {name}: cloud-init {sorted(map(str, a))}, ours "
                      f"{sorted(map(str, b))}\n  {str(config)[:400]}")
    print(f"{len(documents)} documents ({examples} of cloud-init's own examples): "
          f"{dict(tally)}, {len(owners)} of {len(names)} settings used, {wrong} disagreements")
    return 1 if wrong else 0


if __name__ == "__main__":
    args = [int(a) for a in sys.argv[1:]] + [5000, 1][len(sys.argv) - 1:]
    raise SystemExit(main(*args))
