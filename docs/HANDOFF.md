# Handoff

Where the work stands, for whoever picks it up next, on either laptop. A Claude
session on one machine cannot see the chats on the other; this file is what
they share. Read it first. Before stopping, rewrite it (do not append) and push.

**This repository is public: no names, addresses, passwords or tokens.**

_Updated 2026-12-24, on the Linux laptop._

## Now

- Published: **0.1.5**. Next: **0.2.0**. Nothing is tagged.
- `main` has everything finished so far (pull request #3). Start new work with
  `git switch main && git pull`, then a new branch. Do not commit to
  `phase-20-0.1.6`.

## Who is doing what

Both laptops work at the same time. Take only what is in your own column.

| | Linux laptop | Windows laptop |
|---|---|---|
| Now | Fixes found while testing, one pull request each, including `auth init` refusing a second install on purpose. Then LINUX_LAPTOP_TESTS item 1 | ROADMAP item 5: memory use, in words |
| Branch | `linux-0.2.0-tests`, then a `fix/` branch each | `feat/memory-in-plain-words` |
| Done | Items 2, 3 and 4 pass; written up in PORTABILITY.md, "0.2.0 on bare metal" | ROADMAP item 4: one-line install (#5) |
| After that | Stop two tests in `test_cli.py` reading the real installed service, on a `fix/` branch | Nothing claimed |
| Only this laptop edits | `docs/PORTABILITY.md`, `docs/LINUX_LAPTOP_TESTS.md`, `backend/kurukuru/linux_*.py`, `backend/tests/test_cli.py` | `docs/INSTALL.md`, the installer and its build scripts in `tools/`, the memory wording in Settings and `doctor` |

Shared by both, so keep edits small and pull first: this file, `CHANGELOG.md`,
`docs/ROADMAP.md`, `docs/DECISIONS.md`. Two branches can both claim the next
decision number; whoever merges second renumbers.

**Staying in step**

1. `git fetch` before starting, and read this file on `origin/main` and on the
   other laptop's branch: `git show origin/<branch>:docs/HANDOFF.md`.
2. Push your branch when you start a task, when you finish one, and before you
   stop. Work that is not pushed is invisible to the other laptop.
3. To take a task from the other column, change the table and push that first.

## Results from the Linux laptop, for 0.2.0

On bare metal, Ubuntu, KVM, QEMU 10.2.1, from a source checkout.

| Item | Result |
|---|---|
| Setup | Service updated and database migrated cleanly |
| 1. Logout and reboot | Not started |
| 2. Stop, then start at once | **Pass: 10 of 10**, with an SSH session confirmed open at each stop. A plain bind was blocked every time, so the old check would have refused all ten |
| 3. Install from the wheel | **Pass**, one full run under KVM from pipx: launch, SSH, browser console, stop and start, snapshot and restore, terminate. As the background service: not tested |
| 4. Desktop audio left alone | **Pass.** No PipeWire or bus connection and no audio module on any of 21 QEMU processes. QEMU started without the fix connected 3 of 3 times |

Test suite: 1,382 passed, 30 skipped, 3 failed; none is a product fault. Two
fail on any machine whose service uses a custom state directory. The third
depends on import order, and appeared only because the suite was run in parts.

## Waiting for the maintainer

- When to release 0.2.0. Item 1 is still open.
- macOS has never been run. It needs a Mac to test on before anything is claimed.
