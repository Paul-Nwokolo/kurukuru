# Handoff

Where the work stands, for whoever picks it up next, on either laptop. A Claude
session on one machine cannot see the chats on the other; this file is what
they share. Read it first. Before stopping, rewrite it (do not append) and push.

**This repository is public: no names, addresses, passwords or tokens.**

_Updated 2027-01-01, on the Windows laptop._

## Now

- Published: **0.3.0**, on 2026-12-29, from `05630ee`, on GitHub and PyPI. The public
  installer was downloaded logged out and is the file the release run built. **`main`
  is open again**: the hold on merging is over.
- Nothing is planned for a next version. Finished work waits under `[Unreleased]`,
  and the maintainer says when there is enough for a release.
- 0.1.5 users need 0.2.0 or newer for a security fix (#7), and on Ubuntu for VMs being
  killed at logout (#10).
- `main` has everything finished so far (pull requests #3 to #45). Start new work with
  `git switch main && git pull`, then a new branch. Do not commit to
  `phase-20-0.1.6`.

## 0.3.0 is the launch release

The public announcement and its videos point at 0.3.0, so for now fixes come before
features. Nobody tags or releases but the maintainer. What it carried:

1. ~~Debian and Fedora beside Ubuntu, downloaded and verified~~ (#26), done.
2. ~~Several machines described in one file~~ (#28), done. With it, other ports are
   used when Windows has reserved ours (#27).
3. ~~Linux as a supported host: Ubuntu 26.04 with KVM, and only that~~ (#35), done.
   Results are in PORTABILITY.md, "0.3.0 on bare metal".
4. ~~The Windows guest that ignores a stop~~ (#24), done.

A fix from the Linux tests is in too (#34): the backend starts again at once when
something was connected as it stopped.

**The launch videos**, on 0.3.0 as released. The introduction is public on YouTube,
Instagram and TikTok since 2026-12-30. The order after it:

| Video | Made on | State |
|---|---|---|
| How to get started, on Windows | Windows laptop | public since 2027-01-01 |
| A cloud on your own PC | Windows laptop | made; posted after the one above |
| Run your own cloud, no commands: dashboard only | Windows laptop | made; waits for the maintainer's approval |
| WordPress on your PC: dashboard and website only | Windows laptop, moved from the Linux one | made; waits for the maintainer's approval |
| A database you can throw away; three servers from one file | not taken | claim one here first |

"Why it is called Kurukuru" is dropped: the introduction says it. Two or three videos a
week. The maintainer carries the kit and the finished files between the laptops by hand:
**video files and the kit do not go in this repository.**

**Next, on the Windows laptop:** uploading each video once the maintainer approves it,
and the Microsoft Store package. The Store name is not reserved yet: Partner Center shows
an error on Microsoft's side.

## Who is doing what

Both laptops work at the same time. Take only what is in your own column.

| | Linux laptop | Windows laptop |
|---|---|---|
| Now | Nothing claimed: the WordPress video moved to the Windows laptop. Nothing is posted from this laptop. Earlier: LINUX_LAPTOP_TESTS item 7, the smaller checks, is done: three faults found and fixed, in #39 (a container's memory limit) and #40 (the browser console, on every host; since tried on Windows, results below). Measured: the QEMU guest agent does stop a locked Windows guest, and one with unsaved work. Not built: proposal in ROADMAP | The dashboard and WordPress videos, uploading approved videos, and the Microsoft Store package. The console fixes of #40 are tested on Windows, and the one that needed more is merged (#43, results below) |
| Branch | none | none |
| Done | Items 1 to 4 run. All pass, item 1 with the fixes of #10 and #24; written up in PORTABILITY.md, "0.2.0 on bare metal". State directory closed to other accounts (#7). `auth init` for a second install, and the two tests that read the real service (#8). The four ready-made apps and `kurukuru cp` work on Linux; found and fixed WordPress's admin address looping, which affects every host | ROADMAP items 4, one-line install (#5), and 5, memory use in words (#6). README and PyPI page brought up to date. A 0.1.5 install with a running VM taken over by `main`: 13 of 13 checks, one run, without the installer. 0.2.0 and 0.3.0 released. Mistakes in user-data found before launch (#16). Live events (#17). Claude Code plugin (#18). Ports for machines launched together (#19). Ready-made apps, Docker and PostgreSQL (#20). Kurukuru runs as a Microsoft Store package, one run; whether Smart App Control accepts one is not known (DECISIONS #94). WordPress (#22) and a small Kubernetes (#23) as ready-made apps |
| After that | LINUX_LAPTOP_TESTS items 5 and 6. Item 5 needs Windows Server media, item 6 a Windows 11 ISO and `swtpm` | Fixes for whatever people report on 0.3.0 |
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

## Results from the Windows laptop: the console fixes of #40

2026-12-29. Windows 11 Pro build 26300, WHPX, QEMU 11.1.0, Chrome 159.0.8154.113,
Firefox 157.0.1. Source checkouts with a scratch state directory, one Ubuntu 24.04 VM
with 1 GB and `--display virtio`. Visible windows, real clicks and keys. Typing was
checked by what a program on the guest's own screen received. The backend was stopped
with Ctrl-Break, which ends it cleanly.

| Check | `main`, Chrome | `main`, Firefox | 0.3.0, one run each |
|---|---|---|---|
| 1. Backend stopped, started 2 s later: console returns without a click | **2 of 3** | 3 of 3 | Failed in both |
| 2. Backend left stopped: "Disconnected", then Reconnect works | 3 of 3, after 4.5 s | 3 of 3, after 10.7 s | not run |
| 3. One click after leaving fullscreen, then typing | 3 of 3 | 3 of 3 | Lost in Chrome, fine in Firefox |
| 4. Closing the console while fullscreen | 3 of 3 | 3 of 3 | not run |

- **Check 1 is a matter of luck in Chrome.** The backend was down for 4.3 to 5.3 s in
  all, and three tries last 4.5 s. The run that failed was the 5.3 s one. When it worked,
  the console was back 0.1 to 0.7 s after the backend answered.
- **To see it fail:** open the console, stop the backend, wait 3 s or more, start it.
- **Fix, in #43:** it keeps trying for 15 s. Chrome 5 of 5 and
  Firefox 3 of 3 for the same restart, and 3 of 3 in each when down for over 10 s. With
  the backend stopped for good it says "Disconnected" after 16.7 s in Chrome and 21.3 s
  in Firefox. On Linux too, Chromium 156 and Firefox 162: every check passed, with
  "Disconnected" after about 16.5 s in both.
- A refused connection fails at once in Chrome here and after about 2 s in Firefox,
  which is why check 2 differs.
- Two Firefox runs of check 2 were interrupted by another window coming to the front, and
  repeated. Edge was not tested, nor the installed app or its background service.

## Waiting for the maintainer

- Approving each video before it is posted.
- macOS has never been run. It needs a Mac to test on before anything is claimed.
