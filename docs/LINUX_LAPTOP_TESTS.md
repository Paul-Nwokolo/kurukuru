# What to test on the Linux laptop

The bare-metal Ubuntu machine from Phase 19 can answer things the Windows
laptop cannot. This is the list for its next session, most valuable first. Items
1 to 4 decide whether 0.2.0 can be released and whether Linux can be called
supported.

**Which machine is for what**

| | Windows laptop | Linux laptop |
|---|---|---|
| Accelerator | WHPX | **KVM** |
| Windows guests | need the reboot watchdog (qemu#4410) | **reboot on their own, 90 of 90**; the better place to install and test them |
| Windows 11 guests | impossible: no TPM emulation on a Windows host | **possible in principle**: `swtpm` runs on Linux |
| Real logout and reboot of a systemd service | no (WSL allows its user manager only 5 s) | **yes** |
| Desktop audio (PipeWire) | no | **yes** |
| Installer, SmartScreen, reserved ports | **yes** | no |

Record results in PORTABILITY.md under a "0.2.0 on bare metal" heading, and the
short version in [HANDOFF.md](HANDOFF.md). Keep the Phase 19
habits: write down the prediction first, at least three runs each way, and
evidence files under `/srv/kurukuru/logs/`.

## Setup

```bash
git switch main && git pull
cd backend && .venv/bin/pip install -e . && .venv/bin/python -m pytest -q
kurukuru service install     # needed: the service file changed
kurukuru service status      # must not warn about an older unit
```

`/srv/kurukuru` and the `~/.local/share/kurukuru` store that Phase 19 kept as
proof of finding 31 can stay as they are. Rename them aside if they are in the
way; do not delete them.

**Items 2, 3 and 4 passed on 2026-12-24**: see
[PORTABILITY.md](PORTABILITY.md#020-on-bare-metal). **Item 1 failed its
first step** (finding 42), passed its second, and its VMs shut down in time in the
third. With the fix of DECISIONS #89, steps 1 and 3 both
pass. Step 4, the Windows guest, passed on 2026-12-29 at both a logout and a
reboot, once Windows was asked to shut down twice (finding 44). Item 3 has also passed as the
background service, 3 of 3.

## 1. A real logout and a real reboot shut VMs down cleanly

*Why there:* on this side it was tested with `systemctl --user exit` in WSL.
A real logout goes through logind, with its own limit: 120 s in systemd, but
**5 s on Ubuntu**.

1. Lingering **off**, two Linux VMs running. Log out, wait two minutes, log in.
   (Back within 10 s, and nothing is stopped at all.)
2. Same, with lingering on: both VMs must still be running.
3. Lingering on, two VMs running, then `sudo reboot`.
4. As 3, with a Windows guest at its desktop.

*Pass:* each guest's `qemu.log` ends in `reboot: Power down`, the journal says
`User manager is stopping: shut down 2 VM(s)`, and `qemu-img check` is clean. For
Windows, no "shut down unexpectedly" at next boot.
*Watch for:* anything near 100 s; a Windows guest that ignores ACPI will use the
whole 75 s allowance.

## 2. Stop, then start straight away, under KVM

Hold an SSH session open on a VM, `kurukuru stop` it, `kurukuru start` it at
once. Ten times. It failed 6 of 10 in Phase 19. *Pass:* 10 of 10.

## 3. Install from the wheel, not the source tree

Phase 19 ran an editable checkout, so **no VM has yet booted under KVM from a
pipx install**, which is what INSTALL-LINUX tells people to do.

```bash
python tools/build_wheel.py
pipx install --force dist/kurukuru-*.whl
```

Then the scorecard: launch, `ssh web whoami`, console in the browser and type,
stop, start, snapshot and restore, terminate. *Pass:* this is the last gate
before "Linux is supported" can be considered.

## 4. VMs leave the desktop's audio alone

With a VM running: `ss -xp | grep <qemu pid>` must show no `pipewire` or `bus`
connection, and `grep audio- /proc/<pid>/maps` must be empty. (Finding 34; on
this side only the second half could be checked.)

## 5. Windows guests on KVM

Install Windows 10 end to end through the dashboard. The watchdog no longer runs
on Linux, so both of Setup's restarts have to recover by themselves. Then
**Windows Server**, which has never completed an install anywhere. It needs new
media: the Server 2025 ISO in use so far is confirmed bad on two hosts.

## 6. Can Windows 11 work here?

An investigation, not a check. It needs TPM 2.0, UEFI and Secure Boot, and
Kurukuru emits none of them. Run QEMU by hand with `swtpm` and the `ovmf`
package's Secure Boot firmware. If Setup accepts the machine, that is a
phase of its own and a feature no Windows host can offer.

## 7. Smaller, if there is time

- The base image's signed download on a second network (`kurukuru launch` with
  an empty state directory; the log says `matches Canonical's signed checksum`).
- Console in a headed browser and in Firefox, a non-US keyboard, Ctrl+Alt+Del,
  fullscreen, and reconnecting.
- Capacity inside a container with a memory limit: it reports the host's memory,
  so it admits VMs the limit then kills (Q8).
