"""
Setup scripts for a VM's first boot: ``check-user-data``, and reading the file
``launch --user-data`` names.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from kurukuru.cli.client import ApiClient
from kurukuru.cli.errors import CliError, ExitCode
from kurukuru.cli.output import Output
from kurukuru.cli.support import client_of


def register(app: typer.Typer) -> None:
    app.command("check-user-data")(check_user_data)


def read_user_data(source: str) -> str:
    """The text of a file, or of standard input for ``-``."""
    try:
        raw = sys.stdin.buffer.read() if source == "-" else Path(source).expanduser().read_bytes()
    except OSError as exc:
        raise CliError(
            f"Cannot read '{source}': {exc.strerror or exc}.", ExitCode.USAGE
        ) from exc
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        # What `>` writes in Windows PowerShell, so worth naming.
        raise CliError(
            f"'{source}' is not UTF-8 text.", ExitCode.USAGE,
            hint="Save it as UTF-8. Windows PowerShell's '>' writes UTF-16.",
        ) from exc


def describe(problem: dict) -> str:
    where = f"line {problem['line']}" if problem.get("line") else ""
    if problem.get("path"):
        where = f"{where}, {problem['path']}" if where else problem["path"]
    return f"{where}: {problem['message']}" if where else problem["message"]


def warn_about_user_data(out: Output, client: ApiClient, text: str) -> None:
    """Say what looks wrong on the way to a launch.

    Never stops one: the launch itself refuses what cannot be read, and a
    backend that cannot answer this costs a warning, not a launch.
    """
    try:
        problems = client.check_user_data(text)["problems"]
    except CliError:
        return
    for problem in problems:
        if not problem["blocks_launch"]:
            out.warn(f"user-data {describe(problem)}")


def check_user_data(
    ctx: typer.Context,
    file: Annotated[str, typer.Argument(help="A cloud-config file, or - for standard input.")],
    json_out: Annotated[bool, typer.Option("--json", help="Emit JSON only.")] = False,
) -> None:
    """Look for mistakes in a cloud-config without launching a VM.

    Exits 6 if it finds any. Finding none does not mean the setup will work: a
    package may not exist, or a command may fail.
    """
    out = Output(json_mode=json_out)
    result = client_of(ctx).check_user_data(read_user_data(file))
    problems = result["problems"]
    if json_out:
        out.emit(result)
    elif not problems:
        out.human("No problems found.")
        out.note(
            "That covers the settings, not whether packages exist or commands work. "
            f"Checked with the rules of cloud-init {result['cloud_init_version']}."
        )
    else:
        for problem in problems:
            out.human(describe(problem), markup=False)
    if problems:
        raise typer.Exit(int(ExitCode.INVALID))
