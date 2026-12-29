"""
``kurukuru up`` and ``kurukuru down``: several machines described in one file.

Everything here is made of calls any client could make: launch, start, forward,
stop, terminate. The file is not kept anywhere, so what exists is always what
``ls`` says, and running ``up`` again only fills in what is missing
(DECISIONS #98).

A file's machines live in a project of their own. That is what lets ``down``
stop or remove "the machines in this file" without ever meaning one of the same
name that was made by hand.
"""

from __future__ import annotations

import difflib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from rich.markup import escape
from rich.table import Table

from kurukuru.cli.client import ApiClient
from kurukuru.cli.commands_instances import (
    _launch_payload,
    _warn_if_unaccelerated,
    print_app,
    wait_for_app,
)
from kurukuru.cli.commands_user_data import read_user_data, warn_about_user_data
from kurukuru.cli.errors import CliError, ExitCode
from kurukuru.cli.formats import parse_disk_gb, parse_memory_mb
from kurukuru.cli.naming import CLI_NAME
from kurukuru.cli.output import Output
from kurukuru.cli.support import client_of, config_of, resolve_project, wait_for_instance

DEFAULT_FILE = "kurukuru.yaml"

#: Ready-made apps can take many minutes on a slow connection, and the first
#: launch from an image downloads it.
_UP_TIMEOUT = 1800

_TOP = ("project", "machines")
_KEYS = ("image", "app", "preset", "cpus", "memory", "disk", "user-data", "ports")
_NAME = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
_PORT = re.compile(r"^(\d{1,5}):(\d{1,5})(?:/(tcp|udp))?$")


@dataclass
class Machine:
    name: str
    options: dict[str, str] = field(default_factory=dict)
    user_data: str | None = None
    ports: list[tuple[int, int, str]] = field(default_factory=list)


@dataclass
class MachinesFile:
    project: str
    machines: list[Machine]


def register(app: typer.Typer) -> None:
    app.command("up")(up)
    app.command("down")(down)


# --------------------------------------------------------------------------- #
# Reading the file
# --------------------------------------------------------------------------- #
class _Loader(yaml.BaseLoader):
    """Every value as the text that was written.

    YAML would otherwise read ``2222:22`` as the number 133342, a time in base
    60, and hand us a port nobody asked for.
    """


def _mapping(loader: _Loader, node: yaml.MappingNode) -> dict:
    seen: dict[str, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, str):
            raise yaml.constructor.ConstructorError(
                None, None, "this cannot be a name", key_node.start_mark
            )
        if key in seen:
            # YAML keeps the last one and says nothing, which would lose a machine.
            raise yaml.constructor.ConstructorError(
                None, None, f"'{key}' is given twice", key_node.start_mark
            )
        seen[key] = loader.construct_object(value_node, deep=True)
    return seen


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def _unknown(where: str, key: str, known: tuple[str, ...]) -> str:
    near = difflib.get_close_matches(key, known, n=1)
    return f"{where}: there is no setting '{key}'" + (
        f". Did you mean '{near[0]}'?" if near else f". There are: {', '.join(known)}."
    )


def read_machines(source: str) -> MachinesFile:
    """The file, checked as far as it can be without asking the server.

    Every problem at once, and before anything is launched.
    """
    path = Path(source).expanduser()
    if source == DEFAULT_FILE and not path.exists():
        raise CliError(
            f"There is no {DEFAULT_FILE} in this folder.", ExitCode.USAGE,
            hint=f"Name the file: '{CLI_NAME} up FILE'.",
        )
    try:
        document = yaml.load(read_user_data(source), Loader=_Loader)  # noqa: S506 - a BaseLoader
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        where = f"line {mark.line + 1}: " if mark else ""
        raise CliError(f"'{source}': {where}{exc.problem}.", ExitCode.INVALID) from exc
    except yaml.YAMLError as exc:
        raise CliError(f"'{source}': {exc}.", ExitCode.INVALID) from exc

    if not isinstance(document, dict) or not isinstance(document.get("machines"), dict):
        raise CliError(
            f"'{source}' needs a 'machines:' section that names each machine.",
            ExitCode.INVALID,
        )

    problems = [_unknown(f"'{key}'", key, _TOP) for key in document if key not in _TOP]
    project = document.get("project", path.resolve().parent.name)
    if not isinstance(project, str) or not 0 < len(project.strip()) <= 64:
        problems.append("project: needs to be a name of at most 64 characters")
        project = "?"

    machines = [
        _read_machine(name, body, path.resolve().parent, problems)
        for name, body in document["machines"].items()
    ]
    if not machines:
        problems.append("machines: there are none")
    taken: dict[tuple[int, str], str] = {}
    for machine in machines:
        for host, _guest, protocol in machine.ports:
            other = taken.setdefault((host, protocol), machine.name)
            if other != machine.name:
                problems.append(f"{machine.name}: port {host} is already given to {other}")
    if problems:
        raise CliError(
            f"'{source}' has {len(problems)} problem{'s' if len(problems) > 1 else ''}:\n"
            + "\n".join(f"  {p}" for p in problems),
            ExitCode.INVALID,
        )
    return MachinesFile(project=project.strip(), machines=machines)


def _read_machine(name: str, body: Any, folder: Path, problems: list[str]) -> Machine:
    machine = Machine(name)
    if not _NAME.match(name):
        problems.append(
            f"{name}: a name starts with a letter and has 2 to 31 lowercase letters, "
            "digits and hyphens"
        )
    if body in ("", None):
        return machine  # "web:" alone is a machine with nothing special about it
    if not isinstance(body, dict):
        problems.append(f"{name}: its settings go on lines of their own, indented under it")
        return machine

    for key, value in body.items():
        where = f"{name}, {key}"
        if key not in _KEYS:
            problems.append(_unknown(name, key, _KEYS))
        elif key == "ports":
            for item in value if isinstance(value, list) else [value]:
                match = _PORT.match(item) if isinstance(item, str) else None
                host, guest = (int(match[1]), int(match[2])) if match else (0, 0)
                if match and 0 < host < 65536 and 0 < guest < 65536:
                    port = (host, guest, match[3] or "tcp")
                    if port not in machine.ports:
                        machine.ports.append(port)
                else:
                    problems.append(
                        f"{where}: '{item}' is not a port on this computer and one in the "
                        "machine, such as 8080:80"
                    )
        elif not isinstance(value, str) or not value:
            problems.append(f"{where}: needs a value")
        elif key == "user-data":
            try:
                # Beside the file, wherever the command is run from.
                machine.user_data = read_user_data(str(folder / Path(value).expanduser()))
            except CliError as exc:
                problems.append(f"{where}: {exc.message}")
        else:
            try:
                if key == "cpus":
                    int(value)
                elif key == "memory":
                    parse_memory_mb(value)
                elif key == "disk":
                    parse_disk_gb(value)
            except CliError as exc:
                problems.append(f"{where}: {exc.message}")
            except ValueError:
                problems.append(f"{where}: '{value}' is not a number")
            machine.options[key] = value
    return machine


# --------------------------------------------------------------------------- #
# up
# --------------------------------------------------------------------------- #
def _project_of(ctx: typer.Context, client: ApiClient, file: MachinesFile, *, create: bool):
    """The project the file's machines are in, or None if there isn't one yet.

    ``--project`` wins: it is a promise to stay inside one project.
    """
    scope = config_of(ctx).project
    if scope:
        return resolve_project(client, scope)
    found = next((p for p in client.projects() if p["name"] == file.project), None)
    if found is None and create:
        return client.create_project(file.project)
    return found


def _differences(machine: Machine, instance: dict) -> list[str]:
    """What the file asks for that the machine, made earlier, does not have."""
    asked = machine.options
    pairs = [
        ("cpus", int(asked["cpus"]) if "cpus" in asked else None, instance.get("cpus")),
        ("memory", parse_memory_mb(asked["memory"]) if "memory" in asked else None,
         instance.get("memory_mb")),
        ("disk", parse_disk_gb(asked["disk"]) if "disk" in asked else None,
         instance.get("disk_gb")),
        ("app", asked.get("app"), instance.get("app")),
    ]
    return [label for label, wanted, has in pairs if wanted is not None and wanted != has]


def up(
    ctx: typer.Context,
    file: Annotated[str, typer.Argument(help="The file that describes the machines.")] = DEFAULT_FILE,
    timeout: Annotated[
        int, typer.Option("--timeout", help="Seconds to wait for all of them.")
    ] = _UP_TIMEOUT,
    json_out: Annotated[bool, typer.Option("--json", help="Emit JSON only.")] = False,
) -> None:
    """Launch the machines in a file, or start those that are stopped.

    Safe to run again: a machine that exists is left as it is, and only what is
    missing is made. Waits until every machine, and its app, is ready.
    """
    out = Output(json_mode=json_out)
    client = client_of(ctx)
    wanted = read_machines(file)
    deadline = time.monotonic() + timeout

    project = _project_of(ctx, client, wanted, create=False)
    live = {row["name"]: row for row in client.instances()}
    elsewhere = [
        m.name for m in wanted.machines
        if m.name in live and (project is None or live[m.name].get("project_id") != project["id"])
    ]
    if elsewhere:
        raise CliError(
            f"There is already a machine called {', '.join(elsewhere)} outside the project "
            f"'{project['name'] if project else wanted.project}', and names are unique.",
            ExitCode.CONFLICT,
            hint="Rename it in the file. Nothing was launched.",
        )
    broken = [m.name for m in wanted.machines if live.get(m.name, {}).get("status") == "Error"]
    if broken:
        raise CliError(
            f"{', '.join(broken)} could not be launched before and is in the Error state.",
            ExitCode.CONFLICT,
            hint=f"See why with '{CLI_NAME} show {broken[0]}', remove it with "
            f"'{CLI_NAME} rm {broken[0]}', and run this again.",
        )
    # Images are looked up now, so a misspelled one stops this before the first launch.
    names = [m.name for m in wanted.machines]
    payloads = {}
    for machine in wanted.machines:
        if machine.name in live:
            continue
        asked = machine.options
        payloads[machine.name] = _launch_payload(
            client, name=machine.name, mode=None, iso=None, image=asked.get("image"),
            preset=asked.get("preset"), cpus=int(asked["cpus"]) if "cpus" in asked else None,
            memory=asked.get("memory"), disk=asked.get("disk"), accel=None, display=None,
        )
        payloads[machine.name]["peers"] = [n for n in names if n != machine.name]
        if "app" in asked:
            payloads[machine.name]["app"] = asked["app"]
        if machine.user_data is not None:
            payloads[machine.name]["user_data"] = machine.user_data
            warn_about_user_data(out, client, machine.user_data)

    if project is None:
        project = _project_of(ctx, client, wanted, create=True)
    if payloads:
        _warn_if_unaccelerated(out, client, None)

    rows: list[dict] = []
    for machine in wanted.machines:
        existing = live.get(machine.name)
        if existing is None:
            try:
                rows.append(client.create_instance(
                    {**payloads[machine.name], "project_id": project["id"]}))
            except CliError as exc:
                exc.message = f"{machine.name}: {exc.message}"
                if rows:
                    exc.hint = (
                        f"{', '.join(r['name'] for r in rows)} went ahead. Correct the file "
                        f"and run '{CLI_NAME} up' again."
                    )
                raise
            out.note(f"{machine.name}: launching")
            continue
        for label in _differences(machine, existing):
            out.warn(
                f"{machine.name} already exists with another {label} than the file says; "
                "it was left as it is."
            )
        if existing["status"] == "Stopped":
            with out.spinner(f"Starting {machine.name}…"):
                existing = client.start_instance(existing["id"])
            out.note(f"{machine.name}: started")
        rows.append(existing)

    failures: list[CliError] = []

    def attempt(name: str, action):
        """One machine's trouble does not keep the others from being finished."""
        try:
            return action()
        except CliError as exc:
            out.warn(f"{name}: {exc.message}")
            failures.append(exc)
            return None

    def left() -> int:
        return max(1, int(deadline - time.monotonic()))

    running: list[tuple[Machine, dict]] = []
    for machine, row in zip(wanted.machines, rows, strict=True):
        ready = attempt(machine.name, lambda: wait_for_instance(
            client, out, row["id"], targets={"Running"}, timeout=left(),
            label=f"Waiting for {machine.name}"))
        if ready is None:
            continue
        running.append((machine, ready))
        open_already = {
            (f["host_port"], f["guest_port"], f["protocol"]) for f in client.forwards(row["id"])
        }
        for host, guest, protocol in machine.ports:
            if (host, guest, protocol) not in open_already:
                attempt(machine.name, lambda: client.add_forward(
                    row["id"], host, guest, protocol=protocol, description=None))
    finished = []
    for machine, row in running:
        # Judged by the machine, not the file: it may have been made without one.
        if row.get("app"):
            row = attempt(machine.name, lambda: wait_for_app(
                client, out, row, timeout=left())) or client.instance(row["id"])
        finished.append(row)

    if json_out:
        out.emit([{**row, "forwards": client.forwards(row["id"])} for row in finished])
    else:
        _print_machines(out, client, finished)
    if failures:
        raise CliError(
            f"{len(failures)} thing{'s' if len(failures) > 1 else ''} above did not work.",
            failures[0].code,
            hint=f"Run '{CLI_NAME} up' again once it is put right; what works is left alone.",
        )


def _print_machines(out: Output, client: ApiClient, rows: list[dict]) -> None:
    table = Table(box=None, pad_edge=False, header_style="dim")
    table.add_column("NAME")
    table.add_column("STATUS")
    table.add_column("PORTS")
    for row in rows:
        ports = [
            f"127.0.0.1:{f['host_port']} -> {f['guest_port']}"
            + ("/udp" if f["protocol"] == "udp" else "")
            for f in client.forwards(row["id"]) if not f.get("derived")
        ]
        table.add_row(escape(row["name"]), row["status"], ", ".join(ports) or "—")
    out.human(table)
    for row in rows:
        print_app(out, client, row)
    if len(rows) > 1:
        out.note(
            "They reach each other by name, at the port on this computer: the left-hand one."
        )


# --------------------------------------------------------------------------- #
# down
# --------------------------------------------------------------------------- #
def down(
    ctx: typer.Context,
    file: Annotated[str, typer.Argument(help="The file that describes the machines.")] = DEFAULT_FILE,
    remove: Annotated[
        bool, typer.Option("--remove", help="Destroy the machines and their disks instead.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Skip the confirmation prompt.")
    ] = False,
) -> None:
    """Stop the machines in a file. They keep their disks; 'up' starts them again.

    With --remove they are destroyed, disks included.
    """
    out = Output()
    client = client_of(ctx)
    wanted = read_machines(file)
    project = _project_of(ctx, client, wanted, create=False)
    live = {} if project is None else {
        row["name"]: row for row in client.instances(project_id=project["id"])
    }
    # The other way round: what was described first is usually leaned on.
    rows = [live[m.name] for m in reversed(wanted.machines) if m.name in live]
    if not remove:
        rows = [row for row in rows if row["status"] not in ("Stopped", "Error")]
    if not rows:
        out.human("Nothing to do.")
        return
    if remove:
        out.confirm(
            "This permanently destroys "
            f"[bold]{', '.join(escape(r['name']) for r in rows)}[/bold] and their disks.",
            assume_yes=yes,
            action="terminate",
        )
    for row in rows:
        with out.spinner(f"{'Removing' if remove else 'Stopping'} {row['name']}…"):
            done = (client.delete_instance if remove else client.stop_instance)(row["id"])
        out.human(f"{done['name']} is {done['status']}")
