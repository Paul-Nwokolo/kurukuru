# Kurukuru

A local cloud for one machine: launch, stop, snapshot and network VMs from a
dashboard, a CLI or an API, on QEMU. Windows hosts use WHPX; Linux hosts use KVM.
One Python package (FastAPI + SQLite), with a React dashboard inside it.
Published on GitHub and PyPI as `kurukuru`.

## Where things are

| | |
|---|---|
| `backend/kurukuru/` | API (`routers/`), hypervisor (`engines/qemu.py`), CLI (`cli/`), `models.py`, `database.py` |
| `frontend/src/` | dashboard |
| `tools/` | build scripts and hypervisor measurement harnesses |
| `docs/DECISIONS.md` | **why** anything is the way it is, numbered. Search it before changing something that looks odd |
| `docs/ROADMAP.md`, `CHANGELOG.md` | what is next; what is in the coming release |
| `docs/PORTABILITY.md`, `docs/WINDOWS.md` | measured findings: Linux hosts; Windows guests |
| `docs/HANDOFF.md` | where work stands right now, shared by both laptops. **Read it first; update it before you stop** |
| `docs/LINUX_LAPTOP_TESTS.md` | what is waiting to be tested on the second machine |
| `docs/RELEASING.md` | the release procedure. Follow it exactly |

## Two laptops, one project

Another Claude session works on this repository at the same time. Before starting
a task, and again before saying it is done, look at what it is doing:

```bash
git fetch -q --prune && gh pr list && git branch -r --sort=-committerdate | head
git show origin/main:docs/HANDOFF.md      # then the same file on its newest branch
```

Say who has a task by pushing the change to the table in HANDOFF.md **before**
starting it. An open pull request is a claim too: read its files first.
A security problem that is not fixed yet is told to the maintainer, not pushed.

## Commands

```bash
cd backend && .venv/Scripts/python -m pytest -q      # .venv/bin/python on Linux
backend/.venv/Scripts/python -m pytest -q tools
cd frontend && npm run verify                        # not `tsc --noEmit`: it checks nothing here
```

## Rules that have each been learned the hard way

CONTRIBUTING.md has the reasoning. In short:

- **Watch a new test fail** before trusting it: break the code, see it go red.
- **Hypervisor changes need a real VM**, not only fakes. Use a scratch instance:
  its own `KURUKURU_STATE_DIR` and port, never the real `~/.kurukuru`.
- **Never delete a state directory.** Rename it aside.
- **At least three runs** before calling something intermittent fixed.
- **Say what was measured and where.** WSL and TCG results are not bare-metal or
  KVM results, and the docs label them.
- **Do not claim support that has not been shown.** Linux means Ubuntu 26.04 with
  KVM, and nothing else yet (DECISIONS #99).
- Schema changes: add the column to `_ADDED_COLUMNS` in `database.py` as well as
  to the model.
- A route is private unless it is listed in `security.PUBLIC_ROUTES`.
- The CLI talks only to the API, apart from the files
  `test_the_cli_never_reaches_past_the_api` names.
- Supported QEMU starts at 8.0. Check new arguments against that, not only
  against the version installed.
- Branches are `fix/…`, `feat/…` or `docs/…`, one per change, merged by squash
  after CI. No phase numbers. Finished work waits under `[Unreleased]`;
  CONTRIBUTING says when a release is worth making.
- This repository is public. Nothing personal goes in HANDOFF.md or anywhere else.
- Releasing, tagging and publishing are the maintainer's to trigger.
