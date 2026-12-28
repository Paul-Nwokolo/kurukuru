"""Refresh the cloud-config rules Kurukuru checks user-data against.

    python tools/update_cloud_config_rules.py SCHEMA.json VERSION

``SCHEMA.json`` is ``schema-cloud-config-v1.json`` from cloud-init itself. An
Ubuntu machine has it in the ``cloudinit/config/schemas`` directory of the
installed package, and ``cloud-init --version`` prints ``VERSION``. Everything
that does not decide whether a document is valid is dropped, mostly
descriptions, which are three quarters of the file.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "backend/kurukuru/cloud_config_rules.json"

#: What decides validity. ``backend/kurukuru/user_data_check.py`` handles each
#: of these; a keyword it does not know has to be added there first.
KEPT = {
    "$ref", "type", "enum", "required", "properties", "patternProperties",
    "additionalProperties", "minProperties", "items", "minItems", "maxItems",
    "uniqueItems", "minimum", "pattern", "format", "oneOf", "anyOf", "allOf", "not",
}
DROPPED = {
    "$schema", "description", "title", "default", "examples", "label", "hidden",
    "deprecated", "deprecated_version", "deprecated_description",
    "changed", "changed_version", "changed_description",
    # Neither does anything where cloud-init uses it: draft 4 has no
    # prefixItems, and additionalItems needs a list of item schemas.
    "prefixItems", "additionalItems",
}
#: Keywords whose value is a mapping of names to rules, not a rule.
NAMED = {"properties", "patternProperties", "$defs"}


def strip(rule):
    if isinstance(rule, list):
        return [strip(item) for item in rule]
    if not isinstance(rule, dict):
        return rule
    kept = {}
    for keyword, value in rule.items():
        if keyword in DROPPED:
            continue
        if keyword not in KEPT | {"$defs"}:
            raise SystemExit(f"cloud-init uses a rule Kurukuru cannot check: {keyword}")
        if keyword in NAMED:
            kept[keyword] = {name: strip(inner) for name, inner in value.items()}
        elif keyword in ("enum", "required"):
            kept[keyword] = value
        else:
            kept[keyword] = strip(value)
    return kept


def main(source: str, version: str) -> None:
    schema = json.loads(Path(source).read_text(encoding="utf-8"))
    document = {
        "source": f"cloud-init {version}, schema-cloud-config-v1.json, descriptions removed",
        "licence": "Copyright Canonical Ltd. Used under the Apache License 2.0",
        "version": version,
        "schema": strip(schema),
    }
    text = json.dumps(document, indent=1, ensure_ascii=True)
    TARGET.write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"{TARGET}: {len(text) // 1024} KB")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
