"""``kurukuru apps``, and what ``launch`` and ``show`` say about one."""

from __future__ import annotations

import time
from typing import Annotated

import typer
from rich.markup import escape
from rich.table import Table

from kurukuru.cli.naming import CLI_NAME
from kurukuru.cli.client import ApiClient
from kurukuru.cli.errors import CliError, ExitCode
from kurukuru.cli.formats import format_memory
from kurukuru.cli.output import Output
from kurukuru.cli.support import POLL_SECONDS, client_of


def register(app: typer.Typer) -> None:
    app.command("apps")(apps)


def apps(
    ctx: typer.Context,
    json_out: Annotated[bool, typer.Option("--json", help="Emit JSON only.")] = False,
) -> None:
    """List the apps an instance can arrive with: launch NAME --app ID."""
    out = Output(json_mode=json_out)
    found = client_of(ctx).apps()
    if json_out:
        out.emit(found)
        return
    table = Table(box=None, pad_edge=False)
    for column in ("ID", "NEEDS", "WHAT IT IS"):
        table.add_column(column)
    for item in found:
        table.add_row(
            escape(item["id"]),
            f"{format_memory(item['memory_mb'])} · {item['disk_gb']} GB",
            escape(item["summary"]),
        )
    out.human(table)
    out.note(f"Launch one with '{CLI_NAME} launch NAME --app ID'.")


def wait_for_app(
    client: ApiClient, out: Output, instance: dict, *, timeout: float
) -> dict:
    """Poll until the instance's app is ready, or fail saying where to look."""
    name = instance["name"]
    label = f"Setting up {instance['app']} in {name}"
    deadline = time.monotonic() + timeout
    with out.spinner(f"{label}…"):
        while True:
            instance = client.instance(instance["id"])
            if instance.get("app_state") == "ready":
                return instance
            if instance.get("app_state") == "failed":
                raise CliError(
                    f"{instance['app']} could not be set up in '{name}'. The VM is running.",
                    ExitCode.FAILURE,
                    hint=(
                        f"Read the log with '{CLI_NAME} ssh {name} -- "
                        "sudo tail -n 40 /var/log/cloud-init-output.log'."
                    ),
                )
            if instance["status"] != "Running":
                raise CliError(
                    f"'{name}' is {instance['status']}; its app was still being set up.",
                    ExitCode.FAILURE,
                )
            if time.monotonic() >= deadline:
                raise CliError(
                    f"Timed out waiting for {instance['app']} in '{name}'. "
                    "It may still be installing.",
                    ExitCode.TIMEOUT,
                    hint=f"Check '{CLI_NAME} show {name}'.",
                )
            time.sleep(POLL_SECONDS)


def print_app(out: Output, client: ApiClient, instance: dict) -> None:
    """How to use the instance's app, or how its setup is going."""
    if not instance.get("app"):
        return
    app = client.instance_app(instance["id"])
    state = {
        "ready": "[green]ready[/green]",
        "failed": "[red]could not be set up[/red]",
    }.get(app["state"], "still being set up")
    out.human(f"\n{escape(app['name'])}: {state}")
    if app["state"] == "failed":
        out.human(
            f"  log       {CLI_NAME} ssh {escape(instance['name'])} -- "
            "sudo tail -n 40 /var/log/cloud-init-output.log"
        )
        out.human(
            f"  try again {CLI_NAME} ssh {escape(instance['name'])} -- "
            "sudo app-setup"
        )
        return
    for step in app["steps"]:
        out.human(f"  {escape(step['label'])}:  {escape(step['text'])}")
