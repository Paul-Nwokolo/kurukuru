"""
Checking user-data before anything is launched.

A mistake in a cloud-config is found late and in the wrong place: the VM boots,
cloud-init logs a warning inside it, and the part with the mistake is skipped.
This finds what can be found without a VM, using cloud-init's own rules
(``cloud_config_rules.json``, made by ``tools/update_cloud_config_rules.py``).

It never says a document will work. No problems found means only that; the
package may not exist and the command may fail. See DECISIONS #90.

Two kinds of problem:

* **Blocking**: it cannot be read as a cloud-config at all. A launch is refused.
* **Everything else**: cloud-init would complain, skip something, or do other
  than what was meant. A launch still goes ahead, because the guest's
  cloud-init may be older or newer than these rules and is the one that decides.

Messages name keys, never values: values hold passwords.
"""

from __future__ import annotations

import datetime
import difflib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from kurukuru.user_data import UserDataError, parse_user_data

#: YAML aliases let a short document describe an enormous one, so the work is
#: bounded by steps and not by the size of the text.
_MAX_STEPS = 200_000
_MAX_PROBLEMS = 50

_TYPE_NAMES = {
    "array": "a list",
    "object": "a group of settings",
    "string": "text",
    "integer": "a whole number",
    "number": "a number",
    "boolean": "true or false",
    "null": "empty",
}


@dataclass(frozen=True)
class Problem:
    """One thing wrong, and where."""

    message: str
    line: int | None = None
    path: str = ""
    blocks_launch: bool = False


@dataclass(frozen=True)
class _Finding:
    path: tuple
    message: str
    #: Set for "wrong type": what would have been accepted, so alternatives can
    #: be named together.
    wanted: tuple[str, ...] = ()
    #: A choice that was not one of those allowed. When one form of several has
    #: this, the value was probably meant as another form.
    choice: bool = False
    #: The key the finding is about, when that is not the end of ``path``.
    key: Any = None


class _TooMuch(Exception):
    """The step budget ran out."""


@lru_cache(maxsize=1)
def _rules() -> dict[str, Any]:
    path = Path(__file__).with_name("cloud_config_rules.json")
    return json.loads(path.read_text(encoding="utf-8"))


def rules_version() -> str:
    """Which cloud-init the rules came from."""
    return str(_rules()["version"])


def check_user_data(text: str) -> list[Problem]:
    """Every problem found in ``text``, in document order. Empty means none found."""
    try:
        config = parse_user_data(text)
    except UserDataError as exc:
        return [Problem(exc.summary, line=exc.line, blocks_launch=True)]

    root = yaml.compose(text, Loader=yaml.SafeLoader)
    problems: list[Problem] = []

    if re.match(r"\s*##\s*template:\s*jinja", text, re.IGNORECASE):
        problems.append(Problem(
            "Jinja templates are not filled in: Kurukuru adds its own settings, "
            "so values like {{ v1.local_hostname }} reach the VM as they are.",
            line=1,
        ))
    if "users" in config and not isinstance(config["users"], list):
        problems.append(Problem(
            "This replaces the login Kurukuru creates, so 'kurukuru ssh' will "
            "not work. Write users as a list to keep it.",
            line=_line(root, ("users",)), path="users",
        ))
    problems.extend(_repeated_keys(root))

    checker = _Checker(_rules()["schema"])
    try:
        findings = checker.check(config, checker.schema, ())
    except (_TooMuch, RecursionError):
        findings = []
        problems.append(Problem("This is too large to check completely."))

    for finding in findings:
        where = finding.path if finding.key is None else (*finding.path, finding.key)
        problems.append(Problem(
            finding.message, line=_line(root, where), path=_show(finding.path),
        ))

    unique = list(dict.fromkeys(problems))
    unique.sort(key=lambda p: p.line or 0)
    return unique[:_MAX_PROBLEMS]


# --------------------------------------------------------------------------- #
# Where something is
# --------------------------------------------------------------------------- #
def _show(path: tuple) -> str:
    """``("write_files", 0, "path")`` as ``write_files[0].path``."""
    text = ""
    for part in path:
        if isinstance(part, int) and not isinstance(part, bool):
            text += f"[{part}]"
        else:
            text += f".{_name(part)}" if text else _name(part)
    return text


def _name(key: Any) -> str:
    text = str(key)
    return text if len(text) <= 60 else text[:57] + "..."


def _line(node: yaml.Node | None, path: tuple) -> int | None:
    """The line ``path`` is on, or the nearest thing above it that can be found."""
    if node is None:
        return None
    line = node.start_mark.line + 1
    for part in path:
        if isinstance(node, yaml.MappingNode):
            # Backwards: when a key is repeated, the last one is what counts.
            for key, value in reversed(node.value):
                if isinstance(key, yaml.ScalarNode) and key.value == str(part):
                    line, node = key.start_mark.line + 1, value
                    break
            else:
                return line
        elif isinstance(node, yaml.SequenceNode) and isinstance(part, int):
            if part >= len(node.value):
                return line
            node = node.value[part]
            line = node.start_mark.line + 1
        else:
            return line
    return line


def _repeated_keys(root: yaml.Node | None) -> list[Problem]:
    """Keys given twice in one place.

    YAML readers keep the last and say nothing, so the first ``runcmd`` of two
    simply never runs.
    """
    problems = []
    waiting: list[tuple[yaml.Node | None, tuple]] = [(root, ())]
    seen: set[int] = set()
    while waiting:
        node, path = waiting.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, yaml.SequenceNode):
            waiting.extend((item, (*path, i)) for i, item in enumerate(node.value))
        elif isinstance(node, yaml.MappingNode):
            first: dict[tuple[str, str], int] = {}
            for key, value in node.value:
                if not isinstance(key, yaml.ScalarNode):
                    continue
                here = (*path, key.value)
                waiting.append((value, here))
                line = key.start_mark.line + 1
                known = (key.tag, key.value)
                if known in first and key.value != "<<":
                    problems.append(Problem(
                        f"'{_name(key.value)}' is here twice (first on line "
                        f"{first[known]}). Only the last one is used.",
                        line=line, path=_show(here),
                    ))
                first.setdefault(known, line)
    return problems


# --------------------------------------------------------------------------- #
# The rules
# --------------------------------------------------------------------------- #
def _type_of(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, (str, bytes)):  # cloud-init accepts !!binary as text
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "other"  # a date, or a !!set


def _is(value: Any, wanted: str) -> bool:
    actual = _type_of(value)
    return actual == wanted or (wanted == "number" and actual == "integer")


def _same(left: Any, right: Any) -> bool:
    """Equality without Python's ``True == 1``."""
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def _either(options: list[str]) -> str:
    options = list(dict.fromkeys(options))
    if len(options) == 1:
        return options[0]
    return f"{', '.join(options[:-1])} or {options[-1]}"


class _Checker:
    """The part of JSON Schema draft 4 that cloud-init's rules use.

    Its answers are compared with cloud-init's own by
    ``tools/compare_cloud_config_check.py``.
    """

    def __init__(self, schema: dict[str, Any]) -> None:
        self.schema = schema
        self._steps = 0

    def check(self, value: Any, rule: Any, path: tuple) -> list[_Finding]:
        found: list[_Finding] = []
        for keyword, setting in rule.items():
            method = getattr(self, f"_{keyword.lstrip('$')}", None)
            if method is None:
                continue  # $defs, or a neighbour another keyword reads
            self._steps += 1
            if self._steps > _MAX_STEPS:
                raise _TooMuch
            found.extend(method(value, setting, rule, path))
        return found

    def _ref(self, value, setting, rule, path):
        return self.check(value, self.schema["$defs"][setting.removeprefix("#/$defs/")], path)

    def _type(self, value, setting, rule, path):
        wanted = tuple(setting) if isinstance(setting, list) else (setting,)
        if any(_is(value, name) for name in wanted):
            return []
        return [_Finding(path, _wrong_type(value, wanted), wanted=wanted)]

    def _enum(self, value, setting, rule, path):
        if any(_same(value, choice) for choice in setting):
            return []
        shown = _either([json.dumps(choice).strip('"') for choice in setting])
        return [_Finding(path, f"Should be {shown}.", choice=True)]

    def _format(self, value, setting, rule, path):
        # "date" is the only format cloud-init checks on a stock Ubuntu.
        if setting != "date" or not isinstance(value, str):
            return []
        try:
            datetime.date.fromisoformat(value)
        except ValueError:
            return [_Finding(path, "Should be a date like 2027-01-31.")]
        return []

    def _pattern(self, value, setting, rule, path):
        if not isinstance(value, str) or re.search(setting, value):
            return []
        return [_Finding(path, "Is not written the way cloud-init expects.")]

    def _minimum(self, value, setting, rule, path):
        if not _is(value, "number") or value >= setting:
            return []
        return [_Finding(path, f"Should be {setting} or more.")]

    # -- groups of settings ------------------------------------------------- #
    def _required(self, value, setting, rule, path):
        if not isinstance(value, dict):
            return []
        return [_Finding(path, f"'{key}' is missing.") for key in setting if key not in value]

    def _properties(self, value, setting, rule, path):
        if not isinstance(value, dict):
            return []
        found = []
        for key, inner in setting.items():
            if key in value:
                found.extend(self.check(value[key], inner, (*path, key)))
        return found

    def _patternProperties(self, value, setting, rule, path):  # noqa: N802
        if not isinstance(value, dict):
            return []
        found = []
        for pattern, inner in setting.items():
            for key, item in value.items():
                if re.search(pattern, str(key)):
                    found.extend(self.check(item, inner, (*path, key)))
        return found

    def _additionalProperties(self, value, setting, rule, path):  # noqa: N802
        if not isinstance(value, dict) or setting is True:
            return []
        known = rule.get("properties", {})
        patterns = rule.get("patternProperties", {})
        found = []
        for key, item in value.items():
            if key in known or any(re.search(p, str(key)) for p in patterns):
                continue
            if setting is False:
                found.append(_Finding(path, _unknown(key, known, path), key=key))
            else:
                found.extend(self.check(item, setting, (*path, key)))
        return found

    def _minProperties(self, value, setting, rule, path):  # noqa: N802
        if not isinstance(value, dict) or len(value) >= setting:
            return []
        return [_Finding(path, "Has no settings in it.")]

    # -- lists -------------------------------------------------------------- #
    def _items(self, value, setting, rule, path):
        if not isinstance(value, list):
            return []
        found = []
        for index, item in enumerate(value):
            found.extend(self.check(item, setting, (*path, index)))
        return found

    def _minItems(self, value, setting, rule, path):  # noqa: N802
        if not isinstance(value, list) or len(value) >= setting:
            return []
        if setting == 1:
            return [_Finding(path, "Is an empty list.")]
        return [_Finding(path, f"Needs at least {setting} items.")]

    def _maxItems(self, value, setting, rule, path):  # noqa: N802
        if not isinstance(value, list) or len(value) <= setting:
            return []
        return [_Finding(path, f"Takes at most {setting} items.")]

    def _uniqueItems(self, value, setting, rule, path):  # noqa: N802
        if not setting or not isinstance(value, list):
            return []
        for index, item in enumerate(value):
            self._steps += index
            if self._steps > _MAX_STEPS:
                raise _TooMuch
            if any(_same(item, earlier) for earlier in value[:index]):
                return [_Finding((*path, index), "Is in the list twice.")]
        return []

    # -- combinations ------------------------------------------------------- #
    def _allOf(self, value, setting, rule, path):  # noqa: N802
        return [f for option in setting for f in self.check(value, option, path)]

    def _anyOf(self, value, setting, rule, path):  # noqa: N802
        attempts = [self.check(value, option, path) for option in setting]
        return [] if any(not a for a in attempts) else _closest(value, attempts, path)

    def _oneOf(self, value, setting, rule, path):  # noqa: N802
        attempts = [self.check(value, option, path) for option in setting]
        fits = sum(not a for a in attempts)
        if fits == 1:
            return []
        if fits > 1:
            return [_Finding(path, "Can be read in more than one way.")]
        return _closest(value, attempts, path)

    def _not(self, value, setting, rule, path):
        # Only used for a pair of spellings of one setting.
        if self.check(value, setting, path):
            return []
        names = " and ".join(f"'{key}'" for key in setting.get("required", []))
        return [_Finding(path, f"{names} are the same setting. Use one.")]


def _closest(value: Any, attempts: list[list[_Finding]], path: tuple) -> list[_Finding]:
    """What to say when none of several forms fits.

    Listing every form's complaints is what makes schema errors unreadable, so
    pick the form the value was most likely meant to be: one of the right type,
    with the least wrong with it.
    """
    def wrong_type(attempt):
        return [f for f in attempt if f.wanted and f.path == path]

    right_type = [a for a in attempts if not wrong_type(a)]
    if right_type:
        return min(right_type, key=lambda a: (sum(f.choice for f in a), len(a)))
    wanted = tuple(dict.fromkeys(
        name for a in attempts for f in wrong_type(a) for name in f.wanted
    ))
    return [_Finding(path, _wrong_type(value, wanted), wanted=wanted)]


def _wrong_type(value: Any, wanted: tuple[str, ...]) -> str:
    should = _either([_TYPE_NAMES[name] for name in wanted])
    if value is None:
        return f"Has nothing in it. Should be {should}."
    if "string" in wanted and not isinstance(value, (list, dict, set)):
        return f"Should be {should}. Put quotes around it."
    actual = _TYPE_NAMES.get(_type_of(value), "something else")
    return f"Should be {should}, not {actual}."


def _unknown(key: Any, known: dict[str, Any], path: tuple) -> str:
    where = f"a setting of {_show(path)}" if path else "a cloud-init setting"
    message = f"'{_name(key)}' is not {where}."
    close = difflib.get_close_matches(str(key)[:60], list(known), n=1, cutoff=0.75)
    return f"{message} Did you mean '{close[0]}'?" if close else message
