# Handoff

Where the work stands, for whoever picks it up next, on either laptop. A Claude
session on one machine cannot see the chats on the other; this file is what
they share. Read it first. Before stopping, rewrite it (do not append) and push.

**This repository is public: no names, addresses, passwords or tokens.**

_Updated 2026-12-29, on the Windows laptop._

## Now

- Published: **0.2.0**, on 2026-12-24, from `9ad808d`. The hold on merging to
  `main` is over.
- 0.1.5 users need 0.2.0 for a security fix (#7), and on Ubuntu for VMs being
  killed at logout (#10).
- `main` has everything finished so far (pull requests #3 to #25, and #29 to #31). Start new work with
  `git switch main && git pull`, then a new branch. Do not commit to
  `phase-20-0.1.6`.

## 0.3.0 is the launch release

The maintainer wants 0.3.0 to carry as much as is reasonable, because the public
announcement and its videos will point at it. The list is closed: after these,
only fixes. Nobody tags or releases it but the maintainer.

1. Debian and Fedora beside Ubuntu, downloaded and verified. _Windows laptop_, done
   there: #26, waiting to be merged.
2. Several machines described in one file. _Windows laptop_, done there: the pull
   request from `feat/machines-file`, waiting to be merged. Between the two is a fix
   from `fix/reserved-ports`: other ports are used when Windows has reserved ours.
   They are a stack, so they merge in that order.
3. Linux as a supported host. _Linux laptop_, see below.
4. ~~The Windows guest that ignores a stop~~ (#24), done.

**For the Linux laptop, in this order.** Each is one run on KVM unless it fails;
write results in PORTABILITY.md under "0.3.0 on bare metal", and fix what breaks.

1. ~~Item 1 step 4 with #24~~, done.
2. `kurukuru launch NAME --app docker --wait`, then `postgresql`, `wordpress` and
   `kubernetes`. The steps each prints must work as written.
3. `kurukuru cp` both ways, a file and a folder; `kurukuru events --follow`.
4. A pipx install of 0.2.0 with a running VM, upgraded to a wheel built from
   `main`: the VM must still be there and usable.
5. Then open the pull request that says Linux is supported: README, INSTALL-LINUX,
   ROADMAP and the classifiers in `pyproject.toml`. Name only what was tested, by
   distribution and version. If something above fails and cannot be fixed, say
   that here and leave the claim out.

Also, from `feat/machines-file`, which contains all three (none of it has run on
KVM yet):

- `kurukuru launch NAME --image debian --wait`, then `--image fedora`: SSH,
  `cloud-init status --long`, `sudo`, one package installed, a stop and a start.
- `kurukuru up` with the example in docs/CLI.md: the machines must reach each other
  by name. Then `up` again, `down`, `up`, `down --remove`.

## Who is doing what

Both laptops work at the same time. Take only what is in your own column.

| | Linux laptop | Windows laptop |
|---|---|---|
| Now | Whether the QEMU guest agent can stop a locked Windows guest, or one with unsaved work | Nothing being built. Getting ready for the launch: accounts, pictures, videos |
| Branch | `feat/guest-agent` | `feat/more-systems`, `fix/reserved-ports`, `feat/machines-file` |
| Done | Items 1 to 4 run. All pass, item 1 with the fixes of #10 and #24; written up in PORTABILITY.md, "0.2.0 on bare metal". State directory closed to other accounts (#7). `auth init` for a second install, and the two tests that read the real service (#8). The four ready-made apps and `kurukuru cp` work on Linux; found and fixed WordPress's admin address looping, which affects every host | ROADMAP items 4, one-line install (#5), and 5, memory use in words (#6). README and PyPI page brought up to date. A 0.1.5 install with a running VM taken over by `main`: 13 of 13 checks, one run, without the installer. 0.2.0 released. Mistakes in user-data found before launch (#16). Live events (#17). Claude Code plugin (#18). Ports for machines launched together (#19). Ready-made apps, Docker and PostgreSQL (#20). Kurukuru runs as a Microsoft Store package, one run; whether Smart App Control accepts one is not known (DECISIONS #94). WordPress (#22) and a small Kubernetes (#23) as ready-made apps |
| After that | LINUX_LAPTOP_TESTS items 5 to 7. Item 5 needs Windows Server media, item 6 a Windows 11 ISO and `swtpm` | Fixes for whatever the 0.3.0 tests find |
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
| 1. Logout and reboot | **Fails** at logout with lingering off: Ubuntu gives everything 5 s to stop, and both VMs were killed 1.5 s after reaching their power-off stage (PORTABILITY finding 42). **Passes** with lingering on: both VMs kept running. Reboot: both VMs **shut down in time**, once, with the same 5 s limit running out just after. **With the fix (#10):** the logout passes, once, with a guest that needed 16 s, and so does a reboot. **With a Windows guest too, and #24:** both pass, one run each. Without #24, Windows with its display off is killed (DECISIONS #95). A Windows guest that is locked, or has unsaved work open, is **still killed**, 3 of 3 each. Not tried on WHPX: the fix applies there too |
| 2. Stop, then start at once | **Pass: 10 of 10**, with an SSH session confirmed open at each stop. A plain bind was blocked every time, so the old check would have refused all ten |
| 3. Install from the wheel | **Pass**, one full run under KVM from pipx: launch, SSH, browser console, stop and start, snapshot and restore, terminate. As the background service: every step, 3 of 3 |
| 4. Desktop audio left alone | **Pass.** No PipeWire or bus connection and no audio module on any of 21 QEMU processes. QEMU started without the fix connected 3 of 3 times |

Test suite on the #8 branch: 1,396 passed, none failed.

**To run item 1 again after a fix:** launch two VMs named `item1-a` and `item1-b`,
move the old `item1-*.txt` files in `/srv/kurukuru/logs/0.2.0/` aside, and run
`next.sh` there once before each logout and once after each login. The service on
that laptop runs from the checkout, so what is checked out is what is tested.

## Waiting for the maintainer

- macOS has never been run. It needs a Mac to test on before anything is claimed.
