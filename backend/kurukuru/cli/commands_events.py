"""
``kurukuru events`` — read the event log.

A single command rather than a sub-app: there is nothing to do to an event but
read it. With an instance named it shows that instance's history; without one,
everything, which is the shape you want when something went wrong and you do
not yet know what to blame.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Annotated

import typer
from rich.markup import escape
from rich.table import Table

from kurukuru.cli.client import ApiClient
from kurukuru.cli.errors import CliError, ExitCode
from kurukuru.cli.formats import absolute_time, relative_age
from kurukuru.cli.output import Output
from kurukuru.cli.support import client_of, resolve_instance

#: Glyph per kind. ASCII on purpose — this goes to terminals whose font and
#: code page are not ours to assume, and a box-drawing placeholder in place of
#: an emoji is worse than a symbol that was never fancy.
_MARKS = {
    "created": ("+", "cyan"),
    "provisioning_started": ("~", "yellow"),
    "provisioning_succeeded": ("*", "green"),
    "provisioning_failed": ("x", "red"),
    "started": (">", "green"),
    "stopped": ("#", "blue"),
    "terminated": ("-", "dim"),
    "force_terminated": ("-", "red"),
    "errored": ("!", "red"),
    "snapshot_created": ("[]", "cyan"),
    "snapshot_restored": ("<", "magenta"),
    "snapshot_deleted": ("][", "dim"),
    "restarted": ("^", "green"),
    "cloned": ("=+", "cyan"),
    "volume_attached": ("+]", "cyan"),
    "volume_detached": ("[-", "dim"),
    "port_forward_added": ("->", "cyan"),
    "port_forward_removed": ("-x", "dim"),
    "reconciled": ("=", "yellow"),
    "image_import": ("^", "cyan"),
    "auto_restarted": ("^!", "yellow"),
    "app_ready": ("*", "green"),
    "app_failed": ("x", "red"),
}

#: Kinds accepted for --kind, kept in sync with the API's enum by the test that
#: reads the OpenAPI schema. A bad value is a usage error here rather than a
#: 422 from the server, so the message can list the alternatives.
KNOWN_KINDS = tuple(_MARKS)


def register(app: typer.Typer) -> None:
    app.command("events")(events)


def _who(entry: dict) -> str:
    """The person where one is known, else which part of the system it was.

    ``.get`` throughout: a backend older than 0.2.0 sends no username.
    """
    if not entry.get("username"):
        return entry.get("actor", "")
    if entry.get("token_name"):
        return f"{entry['username']} (token: {entry['token_name']})"
    return str(entry["username"])


def events(
    ctx: typer.Context,
    reference: Annotated[
        str | None,
        typer.Argument(
            metavar="[NAME_OR_ID]",
            help="Show one instance's history. Omit for everything.",
        ),
    ] = None,
    kind: Annotated[
        str | None, typer.Option("--kind", help=f"One of: {', '.join(KNOWN_KINDS)}.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", help="How many to show.")] = 50,
    follow: Annotated[
        bool,
        typer.Option(
            "--follow", "-f",
            help="Print new events as they happen, until interrupted. "
            "With --json, one JSON document per line.",
        ),
    ] = False,
    json_out: Annotated[bool, typer.Option("--json", help="Emit JSON only.")] = False,
) -> None:
    """Show what has happened, newest first.

    The log records what the instance rows cannot: every stop and start rather
    than the most recent one, every error rather than the last, corrections the
    reconciler made on its own, and restores — which rewrite a disk and change
    no record anywhere else.
    """
    out = Output(json_mode=json_out)
    client = client_of(ctx)

    if kind is not None and kind not in KNOWN_KINDS:
        raise CliError(
            f"Unknown event kind '{kind}'.",
            ExitCode.USAGE,
            hint=f"Known kinds: {', '.join(KNOWN_KINDS)}.",
        )

    instance_id = None
    if reference is not None:
        # Terminated instances are exactly the ones whose history is worth
        # reading, so they must resolve here.
        instance_id = resolve_instance(client, reference, include_terminated=True)["id"]

    if follow:
        _follow(client, out, instance_id, kind)
        return

    entries = client.events(instance_id=instance_id, kind=kind, limit=limit)

    if json_out:
        out.emit(entries)
        return
    if not entries:
        out.human("[dim]no events[/dim]")
        return

    table = Table(box=None, pad_edge=False, header_style="dim")
    table.add_column("")
    table.add_column("AGE", justify="right")
    if instance_id is None:
        table.add_column("INSTANCE")
    table.add_column("EVENT")
    table.add_column("BY")

    for entry in entries:
        mark, style = _MARKS.get(entry["kind"], ("?", "white"))
        row = [f"[{style}]{mark}[/]", relative_age(entry.get("occurred_at"))]
        if instance_id is None:
            row.append(escape(entry.get("instance_name") or "—"))
        row.extend([escape(entry.get("summary") or entry["kind"]), escape(_who(entry))])
        table.add_row(*row)

    out.human(table)

    # Details are where the reason lives — a failure's stderr, or what the
    # reconciler saw. Printing them inline would bury the timeline, so only the
    # newest entry's is offered, and only when it has one.
    newest = entries[0]
    if newest.get("detail"):
        out.human("")
        out.human(f"[dim]{absolute_time(newest.get('occurred_at'))}[/dim]")
        for line in str(newest["detail"]).splitlines():
            out.human(f"  {escape(line)}")
    if len(entries) == limit:
        out.note(f"Showing the newest {limit}; raise it with --limit.")


#: Between attempts to reconnect. A restart of the backend takes a few seconds.
RECONNECT_SECONDS = 2.0


def _follow(client: ApiClient, out: Output, instance_id: str | None, kind: str | None) -> None:
    """Print events as they arrive, across restarts of the backend.

    Failing to connect at first is an error like any other command's. Losing the
    connection later is not: whoever left this running wants it running, and
    what happened in between is fetched on reconnecting.
    """
    last: str | None = None
    connected_before = False
    lost = False
    try:
        while True:
            try:
                for entry in client.follow_events(instance_id=instance_id, kind=kind, after=last):
                    if entry is None:
                        if lost:
                            out.note("Reconnected.")
                        elif not connected_before:
                            out.note("Waiting for events. Ctrl-C to stop.")
                        connected_before, lost = True, False
                        continue
                    last = entry["id"]
                    _print_live(out, entry, instance_id is None)
            except CliError as exc:
                # Signed out, or the instance is gone: trying again cannot help.
                if not connected_before or exc.code is not ExitCode.UNREACHABLE:
                    raise
            if not lost:
                out.note("Lost the connection. Trying again...")
                lost = True
            time.sleep(RECONNECT_SECONDS)
    except KeyboardInterrupt:
        out.note("Stopped.")


def _print_live(out: Output, entry: dict, name_instance: bool) -> None:
    if out.json_mode:
        # One line each and flushed, so `| jq` and `while read` see it now.
        sys.stdout.write(json.dumps(entry) + "\n")
        sys.stdout.flush()
        return
    mark, style = _MARKS.get(entry["kind"], ("?", "white"))
    # Without the zone: it is this machine's, and on Windows a long name.
    moment = absolute_time(entry.get("occurred_at"))[: len("2027-01-31 09:30:00")]
    cells = [f"[dim]{moment}[/dim]", f"[{style}]{escape(mark)}[/]"]
    if name_instance:
        cells.append(escape(entry.get("instance_name") or "—"))
    cells.append(escape(entry.get("summary") or entry["kind"]))
    cells.append(f"[dim]{escape(_who(entry))}[/dim]")
    out.human("  ".join(cells))
    sys.stdout.flush()
