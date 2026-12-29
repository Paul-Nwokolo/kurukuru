# Portability audit

Everything in this project was written and validated on Windows 11. This is the
record of where that shows: every place the code assumed its host, what the
assumption would have done on Linux, and what was changed.

**Status: Parts A and B complete; Phase 18 packaging built; the [Phase 19 KVM scorecard](#phase-19--the-kvm-scorecard-on-bare-metal) ran on bare metal, all eight questions answered, with findings 27, 28, 30–36 and 38 since fixed for 0.2.0 (Phase 20, DECISIONS #80–82) and [checked there again for 0.2.0](#020-on-bare-metal); Linux still not claimed as working.** Part A was a static audit on the Windows
dev machine; Part B ran the whole thing on Ubuntu 24.04. Both are recorded
here — Part A's findings first, then [what the live run
found](#part-b--live-validation-on-linux), which includes three defects the
static audit could not have caught and which were never Linux-specific at all.

Severity is what the finding does on Linux:

| | |
|---|---|
| **breaks** | the feature does not work at all |
| **degrades** | it works, but wrongly, slowly, or while reporting something false |
| **cosmetic** | no functional effect; wrong, misleading, or a trap for the next change |

---

## Summary

Part A (static audit, findings 1–15) and Part B (live on Linux, findings
16–21). The Part B numbers are the ones worth reading first: the audit found
places where the code named a platform, but running it found places where the
code had never been *exercised* — and those turned out to be the more serious.

| # | Finding | Where | Severity | State |
|---|---|---|---|---|
| 1 | Accelerator probe hardcodes WHPX | `engines/qemu.py` | **breaks** | fixed |
| 2 | `-accel` argument maps everything non-WHPX to TCG | `engines/qemu.py` | **breaks** | fixed |
| 3 | `known_hosts` sent to `os.devnull` writes a real file | `cli/commands_instances.py` | **breaks** | fixed |
| 4 | Private key hardened only on generation | `ssh_keys.py` | **breaks** | fixed |
| 5 | `-cpu qemu64` (a WHPX workaround) applied to every accelerator | `engines/qemu.py` | degrades | fixed |
| 6 | Zombie children report as alive | `engines/process.py` | degrades | fixed |
| 7 | Force-kill starts at SIGKILL | `engines/process.py` | degrades | fixed |
| 8 | "Accelerated" defined as "is WHPX" | `qemu.py`, `main.py` | degrades | fixed |
| 9 | API rejects `accel: "kvm"` | `models.py` | degrades | fixed |
| 10 | Generated cloud-init is CRLF on Windows | `cloud_init.py` | cosmetic | fixed |
| 11 | State lives in a dotfile dir, not XDG | `config.py` | cosmetic | mechanism added, policy deferred |
| 12 | POSIX `ssh` exec could fall through to the Windows path | `cli/commands_instances.py` | cosmetic | fixed |
| 13 | Buffered output lost across `execvp` | `cli/commands_instances.py` | cosmetic | fixed |
| 14 | Windows-only fallback path in a test | `tests/test_images_api.py` | cosmetic | fixed |
| 15 | Platform-specific tests were invisible in a run | suite-wide | cosmetic | markers added |
| — | Ports, sockets, seed ISO, image store, console, encoding | various | — | audited, no change needed |
| 16 | **First launch fails on any fresh install** | `routers/instances.py` | **breaks** | fixed |
| 17 | **`Running` reported ~4 min before the guest is reachable** | `engines/qemu.py` | **breaks** | fixed |
| 18 | Console test hangs forever on POSIX | `tests/test_console.py` | **breaks** (suite) | fixed |
| 19 | Suite depends on the host's free disk and prior downloads | `tests/` | degrades (suite) | fixed |
| 20 | Accelerator probe tests hardcode WHPX | `tests/test_qemu_engine.py` | degrades (suite) | fixed |
| 21 | Shutdown grace is marginal under software emulation | `config.py` | degrades | documented |

**Two numberings for 1–7, kept as they are.** This table and the section
headings below number Part A's first seven findings differently. The table's 1
is the accelerator probe, and the heading numbered 1 is `UserKnownHostsFile`.
The mapping is table 1, 2, 3, 4, 5, 6, 7 = heading 5, 6, 1, 2, 7, 3, 4. Numbers
8 onward agree. Neither is renumbered, because both are cited. A bare "finding
5" in this file's body (as in finding 6's section) means the heading. Findings
22–29 are in the Phase 18 and Phase 19 sections, and 30–39 in [Phase 19's
findings](#found-by-running). Finding numbers exist only in this file.
DECISIONS numbers decisions, and cites a finding only by name ("PORTABILITY's
finding 27", #76).

---

## Paths and filesystem

### 1. `UserKnownHostsFile=os.devnull` writes a real file — **breaks** — *fixed*

`kurukuru ssh` points ssh's `known_hosts` at the null device, because every VM is
`127.0.0.1:<recycled port>` and real host-key tracking there produces a
guaranteed false alarm. It used `os.devnull`, which is the portable-looking
choice and is wrong.

Measured on this Windows host against a live guest, from a scratch directory:

| `UserKnownHostsFile=` | MSYS ssh (Git Bash) | Win32 OpenSSH |
|---|---|---|
| `nul` (= `os.devnull`) | **creates `./nul`** | discards |
| `NUL` | **creates `./NUL`** | discards |
| `/dev/null` | discards | discards |

Git Bash's ssh is a POSIX build. It has no concept of a reserved device name,
so it takes `nul` as an ordinary relative filename and drops a `known_hosts`
file wherever the user happened to be standing — which is how a stray `nul`
appeared in this repo's scratch directory during Phase 8. Win32 OpenSSH
understands `/dev/null`.

So the fix is the opposite of what it looks like: hardcode the **POSIX**
spelling on every platform. `kurukuru/cli/commands_instances.py` now defines
`NULL_DEVICE = "/dev/null"` with the table above beside it, and a test asserts
the CLI never emits the bare device name.

The general lesson, which is why the brief called this the canonical example:
`os.devnull` describes *this process's* platform, not the platform of the
program you are handing the string to.

### 2. Private key permissions asserted only at generation — **breaks** — *fixed*

`ssh_keys._harden_permissions` chmodded 0600 on POSIX, but was called only on
the branch that had just run `ssh-keygen` — which already creates 0600. The
only case it covered was the one that was never at risk.

The cases that break on Linux are the ones where the key arrives another way:
restored from a backup, unpacked from a tarball (tar restores 0644 by default
under a permissive umask), or copied between machines. OpenSSH *refuses* a
group- or world-readable private key, so every `ssh -i` fails with
`UNPROTECTED PRIVATE KEY FILE` and nothing else works.

Hardening now runs on the reuse path too, and covers the directory (0700) as
well as the key (0600). On Windows it remains a documented no-op — mode bits
are not access control on NTFS, and Win32 OpenSSH does its own ACL check.

### Audited, no change needed

- **Path construction.** Every path in the backend is built with `pathlib` and
  `/`; there is no string concatenation and no literal separator. `~` is
  expanded at use time via `expanduser()`, never assumed to be `C:\Users\...`.
- **Traversal defence is case-correct.** `isos.resolve_iso` compares *resolved*
  paths rather than strings, so `..`, absolute paths and symlinks all collapse
  to something that fails containment. On Linux the comparison becomes
  case-*sensitive*, which is stricter, not weaker. The symlink test already in
  the suite is the meaningful one and is platform-neutral.
- **Path length.** Nothing works around the Windows 260-character limit, so
  there is nothing to break elsewhere. (The README's note about deep checkouts
  breaking `python -m venv` is advice to the user, not code.)
- **Atomic writes.** The base-image download and the image import both stream to
  a `.part` file and `Path.replace()` it into position — atomic on both
  platforms.

---

## Process management

### 3. Zombie children report as alive — **degrades** — *fixed*

`os.kill(pid, 0)` succeeds for a **zombie**: a process that has exited but
whose status nobody has collected. Every VM here is a zombie in waiting — it is
spawned as a child of the backend, which throws the `Popen` away and never
calls `wait()`.

On Linux that would make a cleanly shut-down QEMU report alive for as long as
the backend runs. The visible symptom is in `stop_instance`, which polls
`pid_alive` alone: every stop would sit through its full 90-second grace period
and then announce that the guest "ignored ACPI powerdown", before "force
terminating" a process that exited a minute earlier.

Instance *status* is not affected — `_is_running` is two-factor (pid **and**
QMP), and QMP stops answering immediately — which is exactly why this would have
been so annoying to diagnose: the dashboard would look right while stop took 90
seconds.

`_posix_pid_alive` now reaps before probing: `waitpid(pid, WNOHANG)` collects
an exited child (making the pid genuinely disappear), returns 0 for a running
one, and raises `ChildProcessError` for a process we did not spawn — which is
the post-restart case, where init is the parent and a zombie cannot arise.

Windows is unaffected: `GetExitCodeProcess` reports a terminated process as
terminated whether or not anyone collected it.

### 4. Force-kill started at SIGKILL — **degrades** — *fixed*

`terminate_pid` sent `SIGKILL` directly on POSIX. QEMU handles `SIGTERM` by
shutting the machine down and flushing qcow2 metadata; `SIGKILL` cannot be
handled at all and leaves the image needing repair on next open. This is the
backstop path after an ACPI powerdown has already timed out, so it is rare —
but it is precisely the path where the disk is most likely to be mid-write.

Now `SIGTERM` → 5s grace → `SIGKILL`. The Windows path is unchanged and
documented for what it is: `TerminateProcess` is the only mechanism available
for a process with no console, and it is unconditional — a SIGKILL by any other
name.

### Audited, no change needed

- **Detached spawn.** `start_new_session=True` (setsid) with `stdin=DEVNULL` and
  stdout/stderr to a log file is the correct POSIX equivalent of
  `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`, and it was already there. A
  POSIX-marked test asserts the child leads its own session.
- **No shelling out.** Nothing calls `tasklist`, `taskkill`, `ps` or `kill(1)`.
  The Windows-specific work is done through `ctypes` against `kernel32` and is
  reached only behind the platform flag.

---

## QEMU invocation

### 5. The accelerator probe hardcoded WHPX — **breaks** — *fixed*

`_probe_accel` launched QEMU with `-accel whpx,kernel-irqchip=off` on every
platform. On Linux QEMU exits immediately with an invalid-accelerator error, so
the probe would conclude "no acceleration available" and fall back to TCG —
**every VM on every Linux host running under software emulation**, roughly 30×
slower, with `/health` and `/diagnostics` correctly reporting no acceleration
and no indication that the tool never asked for the right one.

The candidate is now chosen by platform, because there is no choice to make
within one — WHPX exists only on Windows, KVM only on Linux, HVF only on macOS:

```python
HOST_ACCELS = {"win32": "whpx", "linux": "kvm", "darwin": "hvf"}
```

A platform not in the map gets TCG with a warning that says so.

Linux also gets a pre-check, because `/dev/kvm` is the overwhelmingly common
failure and QEMU's own message for it is easy to lose in a log. A missing
device and an unreadable one are distinguished, since only one of them has a
fix the user can apply:

- absent → no KVM support, virtualization disabled in firmware, or a VM without
  nested virtualization
- present but not readable/writable → *add the backend's account to the `kvm`
  group*

### 6. `_accel_arg` mapped everything except WHPX to TCG — **breaks** — *fixed*

```python
return "whpx,kernel-irqchip=off" if accel == "whpx" else "tcg"
```

A row that asked for `kvm` would have been launched with `-accel tcg`. This is
the sharp edge behind finding 5: even with the probe fixed, the argument
builder would have quietly discarded the answer. It now maps each accelerator
to its own argument, keeps `kernel-irqchip=off` for WHPX alone (it is required
there and accepted nowhere else), and still falls back to TCG for a name it
does not recognise rather than passing it through to QEMU.

### 7. `-cpu qemu64` applied to every accelerator — **degrades** — *fixed*

`qemu64` exists solely because WHPX dies on `-cpu max`/`host` with
"Unexpected VP exit code 4". Under KVM, `host` is both correct and materially
faster — the guest gets the physical CPU's AES-NI, AVX and the rest instead of
emulated substitutes. Carrying a Windows workaround onto Linux would have
hobbled every guest there for a bug that does not exist on the platform.

Now: WHPX → `qemu64`, KVM/HVF → `host`, TCG → `max`. `KURUKURU_QEMU_CPU_MODEL`
still overrides all of it.

### 8. "Accelerated" was defined as "is WHPX" — **degrades** — *fixed*

Three places asked `accel == "whpx"` to answer "is this hardware-accelerated?":
`QemuEngine.describe()`, `/host/capacity` in `main.py`, and
`resolve_accel`'s fallback logic. The two questions were indistinguishable
while Windows was the only host; on Linux they diverge, and a working KVM host
would have reported `accel_available: false` — the dashboard and `kurukuru doctor`
telling the user to go and fix a problem they do not have.

All three now test membership of `HARDWARE_ACCELS`. `resolve_accel` also
resolves a *foreign* request down to the host's own accelerator (asking for
WHPX on a KVM host gives KVM, with a warning) rather than dropping to TCG,
because the caller's evident intent was hardware acceleration.

### 9. The API rejected `accel: "kvm"` — **degrades** — *fixed*

`KNOWN_ACCELS` was `("auto", "whpx", "tcg")`, so a Linux user naming their own
accelerator got a 422. Now `("auto", "whpx", "kvm", "hvf", "tcg")`, with all
names accepted on all platforms and the driver resolving what the host cannot
provide — a request that was valid yesterday should not start failing because
the backend moved to another machine. `auto` remains the right thing for a
portable client to send, and is the default.

### Deferred to Part B: the display default

`std` VGA is the default and `virtio` the option, and that choice was driven
entirely by WHPX: QEMU's VGA emulation depends on memory dirty-tracking WHPX
does not provide, so a guest that stays in VGA text mode (notably the Ubuntu
cloud image) renders a black console. KVM provides dirty-tracking, so the
limitation very likely does not apply — but "very likely" is how the original
WHPX conclusion was wrong for two phases, and it was only settled by booting a
guest and diffing the framebuffer.

**No change has been made.** The mechanism is already accelerator-keyed, so it
does the right thing either way once the fact is known:
`ACCELS_WITHOUT_DIRTY_TRACKING = frozenset({"whpx"})` means no caveat is
emitted under KVM already. Part B should test it the way the WHPX
investigation did — boot the cloud image on `std` under KVM, inject a
keystroke, diff the framebuffer — and only then decide whether the *default*
should be platform-dependent.

### Binary names and packaging

`qemu-system-x86_64` and `qemu-img` are correct on both platforms; only the
packaging differs. Documented in `.env.example`, along with the reminder that
`KURUKURU_QEMU_SYSTEM_BINARY` / `KURUKURU_QEMU_IMG_BINARY` exist for installs that are
not on `PATH`:

| Distro | Packages |
|---|---|
| Debian / Ubuntu | `qemu-system-x86`, `qemu-utils` |
| Fedora / RHEL | `qemu-kvm`, `qemu-img` |
| Arch | `qemu-full` (or `qemu-base` + `qemu-img`) |

---

## Sockets and networking

### Port allocation is platform-correct by construction — *no change*

`is_port_free` binds the candidate and reports whether the bind succeeded, with
**no `SO_REUSEADDR`** — verified by inspection and by test. That is the
important half: with `SO_REUSEADDR` on Linux a port in `TIME_WAIT` binds
successfully, which is exactly the collision the probe exists to catch.

The platforms do differ here. Measured on this host: with a socket held on
`0.0.0.0:P`, binding `127.0.0.1:P` **succeeds** on Windows, so `is_port_free`
answers "free". On Linux the same bind fails, so it would answer "taken".

That difference is harmless, and the reason is worth writing down: the probe
binds *exactly what QEMU will bind* — same address, same port, same options —
so whatever a platform's rule is, the probe predicts QEMU's outcome on that
platform. This is why the design survives the difference without a branch.

Neither platform's ephemeral port range overlaps the pools in use (2200–2299,
4400–4499, 5900–5999): Linux defaults to 32768–60999, Windows to 49152–65535.
A host with a hand-lowered `net.ipv4.ip_local_port_range` could collide, and
would be caught by the bind probe rather than by a failed launch.

### Loopback binding carries over unchanged — *no change*

VNC, QMP and the SSH forward are `127.0.0.1` literals in the QEMU command line,
and the invariant test asserts no argument anywhere in that line contains
`0.0.0.0`. The command line is identical on both platforms, so the guarantee
holds on Linux for free. Confirm it live in Part B anyway — this is the one
where being wrong publishes every VM's screen to the LAN.

### Recommendation: keep QMP on TCP — *not implemented, by design*

QMP runs over a loopback TCP socket because Windows has no Unix domain sockets.
Linux does, and they would be a genuine improvement in one respect: no port to
allocate, so a third of the port-collision surface disappears along with a
third of `runtime.json`'s pinned state.

**Recommendation: do not.** Supporting both means two code paths through the
QMP client, the port allocator, the runtime file and its migration, in exchange
for removing a collision risk the bind probe already handles and that has never
been observed. Unix sockets also bring their own portability question — path
length limits on `sun_path` (108 bytes) against an instance directory under
`$HOME` — trading a solved problem for an unsolved one.

TCP-everywhere is the simpler system and is good enough. If Part B finds port
exhaustion or collisions in practice, revisit with evidence.

---

## Cloud-init and images

### 10. Generated cloud-init used the host's line endings — **cosmetic** — *fixed*

`build_cloud_init` wrote the `#cloud-config` document in text mode, so on
Windows it was CRLF and on Linux LF — two different documents from one input.
Measured: 11 CRs in the file on this host.

It reaches the guest intact today, but only by accident: the engine reads it
back with `read_text()`, whose universal-newline translation strips the CRs
before they enter the seed ISO. The defect is cancelled, not absent — and the
obvious optimisation (`read_bytes`, skip the re-decode) would uncancel it and
hand cloud-init a CRLF document, which is a class of failure that shows up as a
guest that boots with no user and no key.

Now written with `newline="\n"`, with a test asserting the bytes contain no CR.

### Audited, no change needed

- **The seed ISO is byte-clean.** `seed.py` takes strings, encodes UTF-8 and
  writes through `BytesIO`; no path assumptions and no text mode. pycdlib
  remains the right call on both platforms — it was chosen to avoid
  `genisoimage` on Windows, and avoiding a subprocess is not worse on Linux.
- **The image store** builds every path with `pathlib`, resolves user-supplied
  paths with `expanduser().resolve()`, and reports an unreadable source in terms
  of the backend process's access rather than assuming ownership.

### 11. State lives in a dotfile directory, not XDG — *mechanism added, policy deferred*

`~/.kurukuru/` is conventional on Windows and macOS and *a* convention on
Linux, where the XDG Base Directory spec would put state under
`$XDG_DATA_HOME` (`~/.local/share/kurukuru`).

Changing the default would move every existing install's VMs and keys out from
under it, which presents as "all my instances disappeared". So the default is
untouched and `KURUKURU_STATE_DIR` is the supported way to relocate everything at
once:

```bash
KURUKURU_STATE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/kurukuru"
```

The four directories that follow it (`qemu_dir`, `ssh_key_dir`,
`cloud_init_dir`, `iso_dir`) are re-rooted only when they are still at their own
defaults — an explicitly set directory is a decision and always wins, so
"state on the system volume, ISOs on the big disk" stays expressible. Tests
cover both the re-rooting and, more importantly, that the defaults are
byte-for-byte what they were.

Whether Linux should *default* to XDG is a policy question for Part B, when
there is a Linux user to have an opinion. The CLI's own config file
(`~/.kurukuru/cli.toml`) is deliberately not covered: the CLI does not read
backend settings, by design.

---

## CLI and tooling

### 12–13. The POSIX `ssh` path — **cosmetic** — *fixed*

The POSIX branch does use `os.execvp`, which is correct: ssh takes over the
terminal, so job control, Ctrl-C and the exit status all behave as if it had
been typed. Two flaws around it, both found by writing the test:

- **No terminal statement.** `execvp` does not return, so nothing followed it —
  but nothing *stopped* control reaching the Windows `subprocess.run` below
  either. An explicit raise now makes the branch terminal.
- **Buffers were not flushed.** `execvp` replaces the process image without
  flushing Python's buffers, so anything pending is lost — including the
  `ssh -i ...` line the CLI prints, which is most wanted in exactly the
  redirected run where it would have been dropped.

### Audited, no change needed

- **UTF-8 stream reconfigure is a no-op on Linux.** Verified: `reconfigure()`
  mutates the existing `TextIOWrapper` in place (same object id — no second
  wrapper), and on Linux the encoding is already `utf-8`, so the only change is
  `errors="strict"` → `"replace"`, which is wanted everywhere. The fix was for
  Windows, where a redirected stream defaults to the locale encoding (`cp1252`
  here).
- **Shell completion generates for every target.** Confirmed on this host:
  bash (263 B), zsh (165 B), fish (291 B), powershell/pwsh (804 B), each exiting
  0. PowerShell targets are inert on Linux but harmless, and the command
  validates the shell name rather than emitting a broken script.

---

## Tests

### 14–15. The suite could not say what it had skipped — *fixed*

Two problems, one theme.

`test_images_api.py` fell back to a hardcoded
`C:\Program Files\qemu\qemu-img.exe` when `qemu-img` was not on `PATH` — on
Linux, a path that cannot exist, turning "qemu-img is installed somewhere
unusual" into a silent skip of the entire image-probing suite. It now consults
`KURUKURU_QEMU_IMG_BINARY` (the same override the backend honours) and says so in
the skip reason.

Platform markers are now registered and applied, with `--strict-markers` so a
typo disables nothing quietly:

| Marker | Meaning |
|---|---|
| `windows` | needs a Windows host (Win32 APIs, path separators, ACLs) |
| `posix` | needs a POSIX host (signals, sessions, file modes) |
| `posix_logic` | POSIX *decision logic*, exercised anywhere by substituting syscalls |

`posix_logic` is the interesting one, and its limits should be stated plainly:
it proves the code routes correctly given each syscall outcome — reap before
probing, SIGTERM before SIGKILL, exec rather than spawn. It does **not** prove
the kernel produces those outcomes. That a freshly exited QEMU really presents
as a zombie, and that `waitpid` really clears it, is a Part B observation.

On this Windows host the run is **351 passed, 2 skipped** — the two skips being
the POSIX session test and the Windows-only test that does not apply where it
was run.

---

## Part B — live validation on Linux

Ubuntu 24.04.3 LTS, kernel 6.8, 2 cores / 3.9 GB RAM / 9.8 GB disk, run as a
non-root user (`claude`, uid 1002). Every VM was terminated before the next was
started, to fit the host.

### The test environment had no hardware virtualization

**This is a limitation of the test host, not a finding about the product.** The
box is itself a cloud guest whose provider does not expose nested
virtualization:

```
$ grep -oE 'vmx|svm' /proc/cpuinfo | sort -u    # (nothing)
$ ls -l /dev/kvm                                # No such file or directory
$ systemd-detect-virt                           # kvm
```

So everything below ran under **TCG software emulation**. The backend detected
this correctly and said so in the terms the user needs, which is itself a
Part A fix working:

```
WARNING kurukuru.qemu: Acceleration probe: /dev/kvm does not exist — this host has
no KVM support, or virtualization is disabled in its BIOS/UEFI (or it is itself
a VM without nested virtualization) — falling back to TCG
```

Two brief items therefore **cannot be answered here and are deferred**, not
guessed:

- **Boot time under KVM, compared with Windows/WHPX (~13–23 s).** What was
  measured is TCG on 2 cores: **254 s** first boot, **200 s** restart, **258 s**
  and **309 s** on later launches. That is a number for software emulation on a
  small host and says nothing about KVM.
- **Whether the Ubuntu cloud image renders on `std` VGA under KVM.** The
  Part A question — whether the WHPX text-mode limitation applies to KVM, and
  so whether the display default should be platform-dependent — is untouched.
  It needs a host with `/dev/kvm`, a framebuffer diff, and a keystroke, exactly
  as the WHPX investigation did. What *was* shown is that `std` renders fine
  under TCG (see item 4 below), which was expected and is not evidence about
  KVM either way.

Everything else in Part B was answerable and was answered.

### 16. First launch fails on any fresh install — **breaks** — *fixed*

The most serious finding of the phase, and not a portability defect at all —
Linux is simply where a genuinely fresh install existed for the first time.

```
$ kurukuru launch first-boot --disk 4
first-boot  a66bef5c-…  Pending
$ kurukuru show first-boot
status: Error | Image 'Ubuntu 24.04 LTS (cloud)' is Importing, not Available
```

The built-in Ubuntu image is downloaded **on demand** by the engine
(`ensure_base_image`), so its catalog row sits at `Importing` — "not downloaded
yet" — until something asks for it. `_build_launch_options` required
`Available`, so the first launch was refused **for the absence of the very file
that the launch was supposed to fetch**. The README documents the opposite
("The first launch on a fresh install is slower because it downloads the base
image"), and the engine has the download path; the gate simply never let it
run.

It survived nine phases because every developer machine had already downloaded
the image during an earlier phase, and because the *second* attempt works — the
failed first one leaves the file behind. It would have hit a fresh Windows
install identically.

`_image_is_launchable` now allows `Importing` for the built-in image only.
`Error` still refuses everywhere, including for the built-in: that means the
file is present and unreadable, which downloading does not fix. An imported
image that is still copying is refused as before — nothing fetches those.

Verified on the host that had never downloaded it:

```
08:00:04  launch accepted
08:00:23  Base image download: 544.0 MiB (91%)
08:00:25  Base image ready: …/noble-server-cloudimg-amd64.img (595.3 MiB)
08:04:39  Instance 'first-boot' up in 254.3s (accel=tcg, source=image)
```

Three regression tests pin it, including the case a dev machine can never
reproduce naturally (`test_first_launch_works_before_the_base_image_is_downloaded`).

### 17. `Running` reported four minutes before the guest is reachable — **breaks** — *fixed*

Also not Linux-specific in cause. A slow host is just what makes it visible.

Measured on the first boot: the row said `Running` at **~30 s**, while the
guest did not answer SSH until **254 s**. For 224 seconds the API, the
dashboard and `kurukuru ls` all reported a healthy, addressed instance that refused
every connection.

The cause is in the reconciler's guard. A background pass may promote a row out
of `Provisioning` only if the engine reports `Running` **with an address** —
the comment calls the address "evidence of readiness". For QEMU it is not
evidence of anything: `get_instance_info` synthesised the address from
*liveness* (`pid alive` + `QMP answers`), both true about a second after spawn.
So the guard never fired, and any reconcile pass landing mid-boot promoted the
row. Under WHPX the boot is ~20 s against a 30 s reconcile interval, so the
race is usually missed; under TCG it is won every time.

Two further consequences, both invisible until now:

- `kurukuru launch --wait` returned on an unusable instance. The Phase 8 SSH
  banner pre-flight in `kurukuru ssh` was the only thing keeping the headline
  one-liner working.
- `degraded` — "Running, expected an address, still has none" — was **dead code
  for the only shipping engine**, because QEMU always supplied an address.

The fix makes the address mean what every consumer already assumed: it is
reported only when the guest's SSH banner actually answers. Verified on a real
slow boot:

```
   4s   status=Provisioning   ssh_banner=none
 264s   status=Running        ssh_banner=SSH-     ← now coincident
```

**A follow-on, caught by the same live test.** The first version of this fix
used a 1 s probe budget, which looked generous. On this host the banner takes
**1.01–1.24 s** — the emulated CPU has to run sshd's accept path — so a healthy
guest intermittently reported no address, and `launch --wait && ssh` failed on
a VM that was serving perfectly. The budget is now the same 5 s the engine's
own boot wait already used; inventing a tighter number for the same question
was the mistake. Cost is bounded: a stopped VM refuses instantly, so only a
Running-and-still-booting instance can spend it.

### 18. The console test hangs forever on POSIX — **breaks the suite** — *fixed*

The first full suite run on Linux never finished. `py-spy` on the stuck process
named it precisely: `test_vm_closing_its_socket_ends_the_session`, blocked in
`receive_bytes`, holding an established loopback socket.

The fake QEMU closed its socket to simulate a VM going away. Measured, with the
same script on both platforms:

| | `close()` alone | `shutdown()` + `close()` |
|---|---|---|
| **Linux** | **no EOF — peer hangs forever** | EOF seen |
| **Windows** | `ECONNRESET` (abortive) | — |

Closing a socket that another thread is blocked in `recv()` on does not wake
that thread on POSIX: the descriptor is dropped, the socket survives behind the
blocked call, and **no FIN is sent**. Windows resets the connection instead,
which is why this stood up for nine phases and hung on the first Linux run.

**This is a test-harness defect, not a product defect** — a distinction worth
being precise about. `console.py` handles EOF correctly, and real QEMU needs
none of this: a process exiting closes its descriptors and the kernel sends
FIN. Only a *simulated* departure has to be explicit. `FakeVncServer.close()`
now calls `shutdown(SHUT_RDWR)` first.

### 19. The suite depended on the host's free disk and prior downloads — degrades — *fixed*

With that hang cleared, the first complete Linux run was **67 failed, 284
passed**. Almost all of it was two ambient-state dependencies, not 67 bugs:

- **Free disk.** The host had 4.8 GB free; the `small` preset asks for 5 GB, so
  the capacity check correctly refused, and ~60 tests failed several frames
  away from the cause with `KeyError: 'id'`. The codebase already had the right
  idea — the `small_host` fixture exists so "capacity assertions must not
  depend on whatever the machine running the tests happens to have free" — it
  just was not applied by default. It now lives in `tests/conftest.py` and
  every client fixture depends on it, because *any* test that launches an
  instance is a capacity assertion whether it means to be or not.
- **A previously downloaded base image.** The remaining 18 were finding 16
  above: the tests assumed the built-in image was `Available`, which is only
  true on a machine that has already run one. Fixing the product fixed the
  tests.

### 20. Accelerator probe tests hardcoded WHPX — degrades — *fixed*

Two tests asserted `engine.accel() == "whpx"`, which is a property of the
machine the test was written on. They are now parameterised over
win32/linux/darwin and assert the mechanism — a probe that survives its timeout
means the accelerator works — rather than the answer one host gives. A third
now covers the `/dev/kvm` short-circuit, which is this host's real situation.

### 21. Shutdown grace is marginal under software emulation — degrades — *documented*

Two graceful stops were measured: **89 s** and **46 s**, against a 90 s
`KURUKURU_QEMU_SHUTDOWN_TIMEOUT_SECONDS`. The first came within one second of being
force-killed — and a force-kill of a guest that is mid-shutdown is how a qcow2
ends up needing repair.

The elapsed time is the guest, not the plumbing (see the next section). But the
default was chosen on an accelerated host, and on any TCG host a normal
shutdown can exceed it. Recorded rather than changed: the right number depends
on the guest, and raising it lengthens every genuinely-wedged stop. Users on
software emulation should raise it.

### The two checks Part A flagged for verification

**Does the zombie reap land?** Yes — proven directly rather than inferred. A
real child, spawned through `spawn_detached`, allowed to exit:

```
child pid          : 40225
/proc state BEFORE : Z      (zombie, awaiting reap)
pid_alive() says   : False
/proc state AFTER  : gone
```

And during a real VM stop, polling QEMU's process state every second:

```
0s→46s   R/S alternating   QEMU actively emulating the guest's shutdown
46s      Z                 exited, awaiting reap
47s      gone              reaped
```

Zombie for at most one second. The 46 s and 89 s stops are the guest's own
shutdown under emulation, not the reap — which is finding 21, not a defect in
the Part A fix.

**Does the key-permission repair land?** Yes, and the hard break it prevents
was demonstrated rather than asserted. With the key deliberately at 0644 and
the orchestrator key temporarily authorised so the check is actually reached:

```
@@@@ WARNING: UNPROTECTED PRIVATE KEY FILE! @@@@
Permissions 0644 for '…/id_ed25519' are too open.
This private key will be ignored.
   ↓ the reuse path (get_private_key_path → ensure_keypair) runs
mode now: -rw-------
LOGIN_OK
```

The directory is repaired to 0700 alongside it.

### Everything else, as run

| Brief item | Result |
|---|---|
| 1. Install from the README verbatim | Works, with 3 doc deviations — see below |
| 2. Full lifecycle | launch → SSH → stop → start → terminate, all pass. Boot-time comparison **deferred** (no KVM) |
| 3. Console | RFB 003.008 handshake over the WebSocket bridge, bytes both ways, `console_caveat: None` (correctly not warning under TCG). KVM display question **deferred** |
| 4. ISO boot | Alpine 3.21 to an interactive `boot:` prompt. Framebuffer via QMP `screendump`: 720×400, **5 distinct colours** — renders, not blank |
| 5. Image import | 128 MB qcow2 imported → `Available`; instance overlay's backing file is the **copy in the store**, `backing file format: qcow2` |
| 6. Capacity | psutil figures correct (2 vCPU / 3.8 G / 9 G); arithmetic holds; oversubscription note renders. **cgroups: not applicable** — this is a VM, not a container, so `virtual_memory()` reports the real limit. In a container it would report host totals and overcommit; still open for containerised deployment |
| 7. CLI | Every command exercised; `--json` parses; `ssh` execs with `/dev/null` and leaves no stray file. One-liner `kurukuru launch web-01 --wait && kurukuru ssh web-01 whoami` → `kurukuru`, **exit 0**, 309 s (TCG) |
| 8. Suite | **359 passed, 2 skipped** on Linux; identical on Windows |

Loopback binding confirmed with a live VM, which is the invariant worth
checking on a new platform:

```
LISTEN 127.0.0.1:2200  qemu-system-x86    (ssh)
LISTEN 127.0.0.1:4400  qemu-system-x86    (qmp)
LISTEN 127.0.0.1:5900  qemu-system-x86    (vnc)
```

Nothing on `0.0.0.0`.

### Install deviations (brief item 1)

The README's install steps do not work verbatim on Ubuntu 24.04. All three are
documentation defects:

1. **`python -m venv .venv` fails** — Ubuntu ships no `python`, only `python3`.
2. **`python3 -m venv .venv` also fails** — `ensurepip is not available`,
   needing `apt install python3.12-venv`. Worth noting that the README's
   troubleshooting section already covers an `ensurepip` error and attributes
   it to the Windows path limit; on Linux the same message has a completely
   different cause and fix.
3. **QEMU is not mentioned as a Linux prerequisite.** `qemu-img` was present
   (pulled in by something else) but `qemu-system-x86_64` was not, and the
   Requirements table names only Windows Hypervisor Platform.

What was actually needed:

```bash
sudo apt install python3.12-venv qemu-system-x86 qemu-utils
```

QEMU 8.2.2 from Ubuntu's archive — a different major version from the Windows
box's 10.0.94, which independently confirms the "8.0+ expected" claim.

### Still open after Part B

1. **Boot time under KVM**, and the WHPX comparison. Needs `/dev/kvm`.
2. **The `std` vs `virtio` display default under KVM** — the Part A question,
   unchanged. Boot the cloud image on `std` under KVM, inject a keystroke, diff
   the framebuffer.
3. **`-cpu host` under KVM has never been executed.** Part A made it the
   KVM/HVF choice on the reasoning that passing the physical CPU through is
   correct and faster. That reasoning is sound and entirely untested — this
   host ran `-cpu max` under TCG, as designed.
4. **psutil under cgroups**, for containerised deployment.
5. **Whether Linux guests need the forced resolvers.** `qemu_guest_nameservers`
   works around a Windows SLIRP DNS defect; cloud-init's package install
   succeeded here with the default in place, so it was never tested empty.
6. **macOS/HVF** remains entirely unexercised.

---

## Phase 18 — Linux packaging, without KVM

**Linux is not claimed as working.** This phase built the packaging — a wheel,
a pipx install, a systemd user service, XDG paths, data-safe uninstall, and
`doctor` advice that speaks Linux — and verified it as far as a machine without
a trustworthy hypervisor can. Not one VM was booted under KVM. A packaged
install that has never booted a VM is a packaging milestone, not Linux support.

### Where it was verified, and where it could not be

| Venue | What it can honestly answer | What it cannot |
|---|---|---|
| Unit tests, on both OSes | Every branch of the state-dir policy, the kvm-group diagnosis, the distro → package map, the unit file text and systemctl calls, data removal — all with injected platform, environment and lookups, so the Linux logic runs on Windows and the Windows logic on Linux | Anything about a real kernel, systemd or filesystem |
| GitHub Ubuntu runner (CI) | The backend and tools suites on a real Linux; a pipx install of the built wheel; the installed backend serving the API and the packaged dashboard; state under `~/.local/share/kurukuru`, never `~/.kurukuru`; key dir 0700 and key 0600; `doctor`'s Linux advice with no Windows-only wording | systemd user services (the runner account has no login session to speak of); VM behaviour |
| WSL2 (Ubuntu) | systemd user service install, start, stop, restart, logs; lingering; `data remove` on a real tree with and without a trash; what `KillMode=process` does to a plain child process | **VM behaviour of any kind**: nested virtualization under Hyper-V is unreliable, networking is NAT'd behind a virtual adapter, and there is no display path |
| Bare metal with `/dev/kvm` | Everything in the open-questions list below | — |

**WSL2, as run.** WSL 3.0.1, Ubuntu 24.04.5, kernel
6.18.40.1-microsoft-standard-WSL2, systemd 255 (`degraded` only by
`systemd-binfmt`, a known WSL quirk); the `.wslconfig` caps took effect (3.8 GiB,
2 GiB swap, 4 CPUs). Everything ran under `/home/paul_n` on ext4 — the only
`/mnt/c` access was reading the wheel to copy it in, and no permission result
comes from it. `/dev/kvm` exists there (`crw-rw---- root kvm`, the user not in
the group); recorded, and no VM was launched on the strength of it.

What it established is in INSTALL-LINUX's results table. In short: the pipx
install, XDG placement and owner-only modes, `service install`/`status`/
`restart`/`uninstall`, the unit starting itself with the user manager, live
`doctor` output, every `data remove` path byte-identical, and uninstall leaving
data untouched. `KillMode=process` was measured with a plain `sleep` standing in
for QEMU: the child survived a restart, and under the default it was killed.

Two things it found:

25. **`doctor` asserted an open question as fact** — cosmetic — *fixed*. The
    lingering line said the service stops at logout "and its VMs with it". What
    happens to running QEMU at logout is open question 5. Reworded to say it is
    unverified.
26. **Under WSL, lingering cannot keep the service up** — documented, and now
    detected. With `Linger=yes`, closing the last WSL window still left the
    distribution `Stopped` a minute later: WSL ends the whole instance, so the
    service runs only while a WSL session is open. `doctor` and `service install`
    now detect WSL (`WSL_DISTRO_NAME`, or a kernel release naming Microsoft) and
    say so instead of promising that lingering helps. What lingering does on a
    real machine is still open — WSL cannot answer it.

Also observed: WSL's own `wsl.exe` commands are not logind sessions until the
distribution boots, when WSL opens one for the default user; and
`loginctl enable-linger` for yourself needs root there.

### Found by running on Linux for the first time

The first CI run on Ubuntu found three things the Windows suite could not:

22. **A test fixture raced on Linux and passed on Windows** — degrades (suite) —
    *fixed*. `test_state_migration`'s stand-in QEMU was awaited with 200
    `connect` attempts and no pause. A refused connect takes ~1 s on Windows,
    so that was ample; on Linux it is refused in microseconds, the loop ended
    before the child started, and the test migrated past a "running" VM whose
    port nobody held. Same class as finding 18: a harness timing assumption
    baked in on Windows. Now waits on a time budget and raises if the port
    never binds. The migration code was correct.
23. **The installer tooling read Windows paths as Linux paths** — degrades
    (tools) — *fixed*. `verify_upgrade` parsed `kurukuru.iss`'s
    backslash-separated paths and on Linux produced names with literal
    backslashes. Separators are normalised; its tests run on both platforms.
    The one genuinely Windows-only tool test (the 260-character path budget)
    is skipped elsewhere with that reason.
24. **The CLI kept its own copies of the state directory** — would have broken
    Linux — *fixed before it shipped*. `auth_store` and `naming` each had a
    private `"~/.kurukuru"` literal. With the XDG default, the CLI's token and
    config would have lived in a different tree from the backend's. Both now
    call the one resolver, and a test asserts they agree.

Also found while building it, and fixed: the distro lookup matched Rocky Linux
(`ID_LIKE="rhel centos fedora"`) to Fedora before reaching the RHEL case, and
would have told a RHEL user to install a package that is not in their
repositories. Caught by its own test.

### Observed, not settled: GitHub's Ubuntu runner has `/dev/kvm`

`doctor` on the CI runner reported `/dev/kvm belongs to the 'kvm' group, and
runner is not in it` — the runner image exposes KVM through nested
virtualization. That makes it a cheaper venue than bare metal for some of the
questions below, and it is recorded here so nobody forgets it. It is **not**
bare metal: it is a VM inside a cloud provider's hypervisor, with its own
timing and device behaviour, so a result there narrows a question and does not
close it. Nothing was attempted on it in this phase.

### Open questions for the bare-metal session

Each needs a physical host with `/dev/kvm`. None may be answered from WSL2,
and a WSL2 result must not stand in for any of them.

| # | Question | What would settle it |
|---|---|---|
| 1 | Do VMs launch, boot and run under KVM from a pipx install? | The full scorecard from INSTALL-LINUX: `kurukuru launch web --wait && kurukuru ssh web whoami`, boot time against WHPX's 13–23 s, console, stop, start, terminate |
| 2 | Does `-cpu host` work? Chosen in Phase 9 on reasoning, never executed | Launch with it under KVM; confirm the guest's `/proc/cpuinfo` shows the host model and that it boots no slower than `max` |
| 3 | Should the display default differ under KVM? `std` VGA is the default because of a WHPX dirty-tracking limitation | Boot the Ubuntu cloud image on `std` under KVM, inject a keystroke, diff the framebuffer via QMP `screendump` — the method that settled the WHPX question |
| 4 | Does qemu#4410 (the `system_reset` hang) happen under KVM at all? This decides whether the reboot watchdog is Windows-host-only. **Today it runs on Linux too** — the WSL2 journal shows "Windows reboot watchdog every 30s" at startup — so until this is answered, a Linux host runs a workaround for a defect it may not have | Run `tools/reset_measure.py`'s alternating-runs protocol under KVM; at least three runs each way (decision 40) |
| 5 | Do running VMs survive a service restart (`KillMode=process`) and a logout without lingering? | Restart the unit with a VM running and confirm the backend re-adopts it; log out with lingering off and check what logind's `KillUserProcesses` does to the QEMU process |
| 6 | Console and port forwards on a real network stack | Open the console in a browser and type; add a forward live and connect through it |
| 7 | (carried from Part B) Whether Linux guests need the forced resolvers `qemu_guest_nameservers` works around on Windows SLIRP | Launch with the list empty and check cloud-init's package install |
| 8 | (carried from Part B) psutil's numbers under cgroups, for containerised deployment | Run inside a container with a memory limit and compare `/api/capacity` with the limit |

---

## Phase 19 — the KVM scorecard, on bare metal

**Linux is still not claimed as working.** This is the scorecard for the eight
open questions above, measured on real hardware. All eight are answered. Q4
(the reset hang), Q5's logout half and Q6's browser check ran after the first
five, with the maintainer logging out and supplying the media. Every number
for them below was assembled from the files under `/srv/kurukuru/logs/` it
cites, not from the session's memory.

**The nested-KVM approach was overtaken, not abandoned.** Phase 19 was briefed
to narrow these questions on nested KVM (WSL2, GitHub runners), with every
result labelled as not bare metal
([brief](history/PHASE19_NESTED_KVM_BRIEF.md), kept for the record). Before
any of it ran, a bare-metal Linux host became available, so the questions are
answered here instead. Nothing in this section comes from a nested venue.

### The host, measured

| | |
|---|---|
| OS | Ubuntu 26.04.1 LTS (resolute), kernel 7.0.0-38-generic, systemd 259. **The kernel is newer than most published QEMU testing**, so a KVM behaviour seen here is not automatically what an older LTS kernel does |
| CPU | Intel Core i5-9300H, 8 threads, VT-x. **The same CPU model the WHPX reset-hang reproduction ran on** (`reset_measure.py` docstring) |
| Memory / disk | 14 GiB, no swap. State on `/srv/kurukuru` (98 G ext4); `/` has 10 G free |
| QEMU | **10.2.1** (Debian 1:10.2.1+ds-1ubuntu3.2). The Windows host runs 11.1.0, so every result below carries the version. For Q4 only, also **11.1.1** built from the release tarball into `/srv/kurukuru/qemu-11.1.1` (not system-wide, never used by the product) |
| Python | **3.14.4**, new to this project. CI runs 3.13, not 3.12 as the brief had it |
| KVM access | `crw-rw----+ root kvm`, `user:paul:rw-` from logind `uaccess`. The user is listed in `kvm` (usermod ran during host setup) but no process in the session carries it |
| Install | kurukuru 0.1.5, editable from source in `backend/.venv` — **not** a pipx install |

### Python 3.14 first, so it cannot contaminate a KVM result

Run before any VM, at `4da8350`:

- backend: **1129 passed, 15 skipped** (every skip Windows-only: ACLs, UNC
  paths, ntdll, execvp passthrough, the dotfile-default layout). The CI
  must-run list (POSIX hardening, sessions, qemu-img probes) all ran.
- tools: **120 passed, 15 skipped** (PowerShell parser, PE resources, the
  260-character rule).
- `prove_defences.py`: **12 of 12 breaks proven.**
- Warnings: exactly two distinct ones, neither from 3.14. sqlite3's default
  datetime adapter has been deprecated since 3.12 (via SQLAlchemy), and anyio
  4.15 deprecates the `anyio.abc.BlockingPortal` alias that Starlette 0.49.3's
  test client still uses.

Nothing below is an interpreter effect.

### The scorecard

| # | Question | Ran | Result | Verdict |
|---|---|---|---|---|
| 1 | Launch, boot, run under KVM | The one-liner, then 5 fresh launches and 10 stop/start cycles through the engine's own timers | `launch web --wait && ssh web whoami` → `kurukuru`, exit 0. Up in **14.0, 20.1, 14.7, 14.1, 14.0, 14.1 s** (median 14.1; spawn → SSH banner). Restart **11.0–11.2 s** (n=10). Graceful stop 4.4–12.4 s. All `-accel kvm -cpu host -vga std`, 1 vCPU / 1 GiB, QEMU 10.2.1 | **Works.** At or below WHPX's recorded ~13–23 s. That figure is a range with no per-run samples in the repo, so this is "within, at the bottom", not a ratio. **Not from a pipx install** (editable dev venv). **Found finding 27**, which breaks stop → start within ~60 s |
| 2 | `-cpu host` | 3 fresh launches each of `host`, `max`, `qemu64` (`KURUKURU_QEMU_CPU_MODEL`), guest `/proc/cpuinfo`, `openssl speed -evp aes-256-gcm` | `host`: guest sees *Intel Core i5-9300H*, 94 flags, aes/avx/avx2/sse4_2/rdrand present; AES-GCM 16 KB blocks **4.24 GB/s**; up 14.0/14.1/14.0 s. `max`: identical model, flags and features, 4.33 GB/s, 14.0/14.0/14.2 s. `qemu64`: *QEMU Virtual CPU version 2.5+*, 38 flags, no AES-NI/AVX, **0.10 GB/s**, 14.5/14.9/14.5 s. Host itself: 4.06 GB/s | **Works, and the default is right.** The Phase 9 reasoning holds: about 40× faster AES than `qemu64`, at guest parity with the host. `host` and `max` are indistinguishable under KVM on this CPU, so there is no reason to change. No change proposed |
| 3 | Display default under KVM | Decision 5's method: cloud image on `std`, QMP `screendump`, type `abc⏎`, diff. 3 fresh `std` launches, `virtio` as control | `std`: 720×400 VGA **text mode**, live `login:` prompt; typing changed **245 pixels, 3 of 3** and moved it to `Password:` (frames viewed, not just counted). `virtio`: 1280×800, 235 px changed. Under WHPX the same guest on `std` was blank | **The WHPX limitation does not apply under KVM.** `std` renders text-mode guests, so the default is already right on Linux, and `ACCELS_WITHOUT_DIRTY_TRACKING = {"whpx"}` already gives no caveat. No change proposed |
| 4 | qemu#4410 `system_reset` hang under KVM | 60 raw-QEMU trials (10.2.1 and 11.1.1 × Windows template disk, Windows installer ISO, Ubuntu control), 30 through Kurukuru, Setup's two real restarts, and a SIGSTOP proof that the detector sees a hang. [Q4 results](#q4-results-the-hang-does-not-reproduce-on-kvm) | **90 of 90 recovered**, and both real restarts recovered unaided. The watchdog never fired. `-accel kvm` with `kernel-irqchip=off` is **refused** by both builds | **Proven: the configuration the hang was seen in cannot be entered under KVM. Likely, not proven: the defect is WHPX's.** The watchdog has no work to do on Linux. Recommend scoping it (finding 38) |
| 5 | Survive a service restart; a logout without lingering | Restart: `service install` (drop-in for the state dir), VM running, `systemctl --user restart kurukuru`. Logout: three arms, the maintainer logging out with `probe.sh` armed. [Q5 results](#q5-results-a-controlled-pair-and-the-teardown) | **Restart: survives.** QEMU pid 108279 and the guest `boot_id` unchanged; backend 108190 → 108326; still `Running`. QEMU reparents to the user manager (pid 3339, subreaper) and **stays in `kurukuru.service`'s cgroup**. The re-adopted VM's console works (274 px on typing), it stops cleanly in 11.4 s with no zombie, and it starts again. **Logout, lingering on:** the running VM survives either way. New launches fail in 3.0 s with only the seat ACL, and succeed (14.0, 14.1 s) with the `kvm` group. **Logout, lingering off:** the VM is SIGKILLed by the user manager's teardown | **Settled.** H-fd and H-kill both confirmed. The only variable between the two lingering arms was group membership, which **validates `doctor`'s ACL warning (DECISIONS #75)**. Found findings 30 and 32 |
| 6 | Console and port forwards | Ticketed WebSocket with an RFB client (handshake, full frame, keys, incremental update); live `net forward`. Then a real browser: headless Chromium driving the dashboard. [Q6 results](#q6-results-the-browser-console-works) | Console: RFB 3.8, security None, typing changed 256 px (virtio) and 274 px (std); ticket replay refused, **close 4401**. Forward: live `hostfwd_add` bound **127.0.0.1:8080** (QEMU's pid), served the guest's page, gone after `unforward`. Every QEMU listener on loopback, none on 0.0.0.0. **Browser:** connected in 208–209 ms; Enter and typing changed 15–60× the idle floor, 2 of 2 runs | **Works**, in headless Chromium, on a US layout. Headed browsers, Firefox, other layouts, Ctrl+Alt+Del, fullscreen and reconnect untested. Found finding 36 |
| 7 | Do Linux guests need the forced resolvers? | `KURUKURU_QEMU_GUEST_NAMESERVERS='[]'` (3 launches) vs default (2) | SLIRP: guest DNS `10.0.2.3`; cloud-init apt **45 Hit/Get, 0 resolution errors**; `cowsay`, confirmed absent from the image, fetched from archive.ubuntu.com and installed. Forced: `1.1.1.1 8.8.8.8`, all lookups resolved | **Not needed on this Linux host.** SLIRP's DNS proxy works here. The workaround is a Windows SLIRP defect. See proposals |
| 8 | psutil under cgroups | A second backend under `systemd-run --user --scope -p MemoryMax=2G -p CPUQuota=200%` and `taskset -c 0,1`; confirmed in `/proc` | Process: `memory.max 2147483648`, `cpu.max 200000 100000`, `Cpus_allowed_list 0-1`. `/api/capacity`: **8 CPUs, 15,315 MB total, 13,267 MB allocatable, 8 vCPUs max per instance** | **Confirmed wrong: the limits are ignored.** It would admit a VM that the cgroup's OOM killer then kills. A cgroup is the mechanism; a real container (docker/podman/lxd, none installed) may add lxcfs, which would change the answer, so that remains untested |

### Q5: the logout predictions, written before the probes ran

Two mechanisms, and they act in *different* arms. Each arm has its own
discriminating observation.

- **H-kill (the manager stops).** Without lingering, logind stops
  `user@1000.service` about 10 s after the last session ends
  (`UserStopDelaySec`). The user manager stops `kurukuru.service`, which with
  `KillMode=process` signals the backend only. QEMU stays in that unit's
  cgroup, and so inside `user@1000.service`. When the manager's own process
  exits, `user@1000.service`'s `KillMode=mixed` sends **SIGKILL** to everything
  left (systemd.kill(5): "if processes still remain after the main process of
  a unit has exited"). Nothing sends QEMU a SIGTERM.
- **H-fd (the ACL goes, the fd stays).** With lingering, the manager and
  backend survive, and logind withdraws `user:paul:rw-` when the seat session
  ends. Linux checks permission at `open()`, so a running QEMU keeps its
  `/dev/kvm`, VM and vCPU fds and keeps running. A *new* QEMU's `open()` gets
  EACCES. The backend memoises its accelerator answer in `self._accel` for
  its whole lifetime, and a launch failure clears only the on-disk cache. So
  every new launch is still started with `-accel kvm` and fails at once ("exited
  during boot"), and none falls back to TCG until the backend restarts.

| Observation | Arm A (Linger=yes) under H-fd | Arm A if H-fd is wrong | Arm B (Linger=no) under H-kill | Arm B if H-kill is wrong |
|---|---|---|---|---|
| `user:paul` ACL entry after logout | **absent** | present (not withdrawn) | (unobservable: no probe) | — |
| existing VM | **alive**, same `boot_id`, guest still executing | dead (something else kills it) | **dead** | alive (orphaned, re-adopted at login) |
| QEMU's `terminating on signal 15` line | none | — | **none** (SIGKILL is silent) | present, if SIGTERM instead |
| journal | — | — | `user@1000.service` stopping, then QEMU killed | — |
| `os.open("/dev/kvm")` / raw `qemu -accel kvm` | **EACCES** / "Permission denied" | ok | — | — |
| new launch 1, new launch 2 | **both fail**, both still `-accel kvm` | succeed | — (the probe never runs: it dies with the manager) | probe output appears |
| `qemu-img check` of the killed VM's disk | — | — | run; leaked clusters possible | — |

**What decides it.** In arm A, the existing VM *alive and executing* together
with a fresh launch *failing* is H-fd. Either one alone is not. In arm B, the
VM gone with no signal-15 line is H-kill by SIGKILL. The line present would
mean SIGTERM. The VM alive would mean neither.

The order matters. The user manager running now (pid 3339) predates the
usermod, so it has no `kvm` gid. Arm A must run first, while lingering keeps
*that* manager alive across logout. After the first full logout without
lingering, the next manager starts with the group, and the ACL-only state
cannot be recreated.

### Q5 results: a controlled pair, and the teardown

The logout half became three arms. The first two are a controlled pair: both
with lingering on, differing only in whether the backend carried the `kvm`
group. The predictions above were written before any of them ran.

| Arm | Lingering | Backend's `/dev/kvm` grant | Existing VM after logout | Two new launches after logout | Evidence |
|---|---|---|---|---|---|
| **A0** | on | **seat ACL only**: backend 108326, groups `4 24 27 30 46 100 111 114 1000`, no 991 | **survived**: QEMU 108452 still running at 23:06:10, the same pid as at 21:18 | **both failed**, each "exited during boot" **3.0 s** after spawn, both still `-accel kvm` | `/srv/kurukuru/logs/q5-A0-acl-only-journal.txt`; groups from `logout-probe-211859.txt` |
| **A** | on | **group**: backend 173988, groups include **991** | **survived**: pid 179014 alive, **same `boot_id`**, **4 kvm fds held**, guest executing (loop 677 ms, uptime 219.73 s) | **both succeeded**, up in **14.0 s** and **14.1 s**, `accel=kvm` | `q5-A-baseline.txt`, `q5-A-probe.txt`, `q5-A-after.txt` |
| **B** | **off** | group | **killed**: see below | not run: the probe died with the manager, as predicted | `q5-B-baseline.txt`, `q5-B-probe.txt`, `q5-B-after.txt` |

**What A0 and A settle.** The logout and the lingering were the same in both
arms. Group membership was the only difference. With only the seat ACL, the
running VM kept its open fds and lived, and every new `open()` lost access.
With the group, both kinds of access lasted. That is H-fd exactly, and it is
the claim `doctor`'s ACL warning already made (DECISIONS #75): "A seat ACL from
systemd-logind lasts only while you are logged in at this machine. A backend
that keeps running after logout (lingering) … cannot rely on it; group
membership is what lasts." **That wording had never been measured. These arms
validate it.**

**What B settles.** At logout with lingering off, logind stopped
`user@1000.service` 10 s after the last session ended (23:40:25 → 23:40:35).
The manager stopped `kurukuru.service`, the backend shut down cleanly ("Application shutdown complete"), and systemd logged
`kurukuru.service: Unit process 179014 (qemu-system-x86) remains running after
unit stopped`. In the same second, `user@1000.service: Killing process 179014
(qemu-system-x86) with signal SIGKILL`. QEMU's log gained no
`terminating on signal 15` line. That is H-kill by SIGKILL, as predicted.
`qemu-img check` of the killed VM's disk afterwards: "No errors were found on
the image". **That is one sample, of an idle guest.** It says nothing about a
guest killed mid-write.

**Limits.**
- **A0's record is the journal alone.** `probe.sh` truncates
  `q5-A-probe.txt` when it is armed, so the later arm-A run overwrote A0's
  probe output. The journal shows "exited during boot". QEMU's own message
  (the expected `Could not access KVM kernel module: Permission denied`) was in
  the probe instances' `qemu-process.log`, which went with them when they were
  terminated. **EACCES is the inference, not a preserved line.** A0's
  `boot_id` check was likewise not preserved, so A0's "survived" rests on the
  pid alone.
- **An earlier A0 attempt is excluded.** Its seat session ended at 22:34:16
  and a new one began at 22:34:21. Its launches at 22:35:21 therefore ran with
  the seat held again, and both succeeded. The export records it as
  confounded.
- **Lingering on in A0 is inferred from the journal**, not read from
  `loginctl`. Manager 3339 outlived the 22:40:04 logout by more than five
  minutes. Without lingering, B shows the manager stopping in 10 s.

Two findings came out of this: [30 and 32](#found-by-running).

### Q4: what the reset-hang comparison can and cannot conclude

*Written before any Q4 trial ran. It is kept as written, apart from this
paragraph's correction and the table's two filled-in rows. The results follow
in the next section.*

The protocol is the 36 recorded in docs/WINDOWS.md, and **36 is a sum of
three different protocols**, not one:
- **20**: four configurations × 5 (i440fx + `hpet=off` + `rtc=localtime` +
  Hyper-V enlightenments, and plain `q35 -cpu Westmere`, each with and without
  CD eject), on a template disk frozen at "Windows needs to restart", with an
  in-process QMP `system_reset` (WINDOWS.md:560-572).
- **6**: at `-smp 1`, "alternating, both eject arms" (WINDOWS.md:601-603).
  The configuration and disk are not restated, so they are read as the same
  template protocol.
- **10**: on QEMU 11.1.1 (WINDOWS.md:604-607). **Its disk state and
  configuration are recorded nowhere.**

The 20 and the 6 ran on the 11.1.0 dev snapshot. The committed tool's own
protocol (`tools/reset_measure.py`: blank disk, installer ISO) is none of the
36. It was run once by hand and twice through the tool, all three hung, on
that snapshot, and one further attempt was excluded for boot-phase bimodality
(commit e86cb77's message). Under KVM, add one arm the
WHPX side could not have: `kernel-irqchip=off` (userspace irqchip, which WHPX
requires) against KVM's default in-kernel irqchip.

- **The CPU is not a variable.** The WHPX reproduction ran on an i5-9300H; so
  does this host.
- **QEMU 10.2.1 here vs 11.1.0/11.1.1 there is a variable, asymmetrically.**
  If the hang *reproduces* under KVM on 10.2.1, the defect is neither
  WHPX-specific nor new in 11.x. The watchdog is then needed on Linux, and the
  version difference cannot explain it away. If it *does not reproduce*, two
  explanations compete: "the defect is in the WHPX path" and "it arrived after
  10.2.1". The second can be excluded only by repeating the KVM runs on an
  11.1.x build here (a source build, or a newer distro package). Until then a
  clean KVM result supports gating the watchdog to Windows hosts and does not
  prove it.
- The WHPX control should be re-run in the same period, as the brief required
  (decision 40: that host is bimodal).

**Is this host enough?** On the distribution's QEMU alone, only half of it:
a reproduction on 10.2.1 settles Q4, and a clean run does not. Ubuntu 26.04
has nothing newer than 10.2.1. **With a QEMU 11.1.1 built from source here, it
is enough either way.** 11.1.1 is the tagged release the WHPX side reproduced
on 10/10, so KVM against WHPX is then compared at the same version, on the
same CPU model, with the same media. The 10.2.1 runs become a third cell, and
they tell us whether the defect is older than 11.1. The build needs
`ninja-build meson libglib2.0-dev libpixman-1-dev libslirp-dev flex bison
libfdt-dev` (one `sudo apt install`). It installs under `/srv/kurukuru`, never
system-wide, and `reset_measure.py --qemu` points at it.

| | 10.2.1 (Ubuntu) | 11.1.1 (tag) |
|---|---|---|
| WHPX, Windows host | not measured | **36/36 hang**: 10 on 11.1.1 (disk state unrecorded), 26 on the 11.1.0 dev snapshot (20 + 6, template disk) |
| KVM, this host | **0 hangs in 30** (results below) | **0 hangs in 30** (results below) |

What stays out of reach even then: the WHPX × 10.2.1 cell. It is not needed
to decide the watchdog's gate, which is a question about the accelerator at
the version we ship against.

### Q4 results: the hang does not reproduce on KVM

**Harness.** `tools/reset_matrix.py`, its header has the re-run commands.

**Raw-QEMU setup.** Each raw trial uses a fresh qcow2 overlay and one QEMU
process. The guest boots, then gets a QMP `system_reset`.
- **Command line:** mirrors `reset_measure.py`'s: `q35`, `-cpu Westmere`,
  AHCI, e1000e, std VGA, xHCI, 2 vCPU / 4 GiB. It differs in two places,
  `-accel kvm` and `-audio none`.
- **Windows recovery:** after the reset, a frame of 8 colours or fewer
  (SeaBIOS), or a `RESET` event and a changed frame, then a graphical frame
  held for 10 s.
- **Linux recovery:** a new `login:` on the serial console.
- **The detector is proven** to call a hang (section after the table).

**The Windows template** was built on KVM with the 20's recipe: Setup driven
through its copy phase with QMP `send-key`, then frozen by `-no-reboot` at
Setup's own restart. No product key was used. The build's working files
were removed with the rest of Q4's scratch, so the build itself is not cited
here. The cells' frames are its evidence: every template trial booted to the
"restart" state and saw SeaBIOS on reset. The ISO is
`Win10_22H2_EnglishInternational_x64v1.iso`, 6,135,633,920 bytes, sha256
`edc53c5c…42b59d2`, which matches Microsoft's published hash. The only copy is
at `/srv/kurukuru/isos/`, and all ten recorded Windows command lines under
`logs/q4/` use that path.

| Cell | QEMU | n | Result | Recovery (s) | Evidence, `/srv/kurukuru/logs/q4/` |
|---|---|---|---|---|---|
| Windows, template disk | 10.2.1 | 10 | **10 PASS** | 7.9 ×9, 12.8 | `20261019T222404-kvm-10.2.1-win-template` |
| Windows, template disk | 11.1.1 | 10 | **10 PASS** | 7.9–17.1 | `20261019T221604-kvm-11.1.1-win-template` ‡ |
| Windows, installer ISO (the committed tool's protocol) | 10.2.1 | 10 | **10 PASS** | 13.0 ×10 | `20261020T045524-kvm-10.2.1-win-iso` |
| Windows, installer ISO | 11.1.1 | 10 | **10 PASS** | 12.9–13.1 | `20261019T232843-kvm-11.1.1-win-iso` |
| Ubuntu cloud image (control) | 10.2.1 | 10 | **10 PASS** | 130.2–131.2 | `20261019T224815-kvm-10.2.1-linux` |
| Ubuntu cloud image (control) | 11.1.1 | 10 | **10 PASS** | 130.2–131.2 | `20261019T220459-kvm-11.1.1-linux` ‡ |
| `kernel-irqchip=off` | both | — | **cannot be run** | — | `kernel-irqchip-off-refusal.txt` |

- **Every Windows trial** showed the 2-colour SeaBIOS frame and then graphics
  again, and `query-status` said `running` after each reset.
- **The cells on the fixed event watcher** (the 10.2.1 cells and both ISO
  cells) show exactly one host and one guest `RESET` per trial.
- **‡ These two cells ran on the first event watcher, which lost events.** Their
  `RESET` counts are short in some trials (Windows
  `[0,2,2,2,0,2,1,2,2,0]`), so **their verdicts rest on frames and serial
  output, not event counts**. Windows: all 10 trials saw a frame of ≤ 8
  colours and then held graphics. Ubuntu: a new `login:` each time.

**Through Kurukuru** (QEMU 10.2.1, a second backend on port 7843 with its own
state directory; the instance is `q4win`, the engine's Windows command line
`-machine pc,hpet=off -accel kvm -cpu host -rtc base=localtime`):

| Arm | Watchdog | n | Result | Evidence |
|---|---|---|---|---|
| **Setup's own restart**, mid-install, guest-initiated | off | 1 | **recovered unaided**: 2-colour SeaBIOS frame at 321.8 s, graphical at 330.5 s, same pid 203627 | `20261019T225021-kurukuru-setup-own-reboot/trace.tsv` |
| **Windows' second automatic restart**, after "Getting ready" | off | 1 | **recovered unaided**: SeaBIOS at 108.0 s, graphical at 116.7 s, same pid, then OOBE | `20261019T225856-kurukuru-setup-second-reboot/trace.tsv` |
| QMP `system_reset` | off | 10 | **10 PASS**, 7.8–22.0 s | `20261019T230312-…-watchdog-off` |
| Product restart (`/restart`) | off | 10 | **10 PASS**, graphical 17.0–29.6 s after the API returned | `20261019T230936-…-product-restart` |
| QMP `system_reset` | **on** | 10 | **10 PASS**, 7.9–19.9 s | `20261019T232246-…-watchdog-on` |

**The two real restarts are the strongest evidence in the set.** They are the
same two restarts that hung in the real install behind DECISIONS #57:
Setup's internal reboot, then Windows' own OOBE reboot. On WHPX each needed a
fresh process. On KVM both came back inside the same process with no help.

**Every watchdog firing: none.** The watchdog could fire only in the
watchdog-on arm. The backend's journal has no `Watchdog:` line, and the
instance has no `AUTO_RESTARTED` event (`kk-q4-journal.txt`). In the other
arms it was off. That is confirmed by the absence of its startup line
("Windows reboot watchdog every 30s"), which appears only after the
backend's restart at 23:22:09.

**The detector sees a real hang.** SIGSTOP on QEMU after `system_reset`, the
same harness otherwise:
- Ubuntu: **HANG** at 300.1 s, 0% CPU, 0 resets
  (`20261019T215642-proof-sigstop-linux`).
- Windows: **HANG** after 302.8 s, 0% CPU, 0 resets
  (`20261019T221036-proof-sigstop-windows`).

The PASS results are not the detector failing to see a hang.

**The conclusion, in two parts that must not be merged.**

**PROVEN: the configuration WHPX required is unreachable under KVM.** Under
WHPX the engine passes `-accel whpx,kernel-irqchip=off`, because WHPX has no
in-kernel irqchip (`engines/qemu.py:744-751`), and every one of the 36 hung
with it. QEMU rejects `-accel kvm` with `kernel-irqchip=off`: "KVM does not support userspace APIC"
(`target/i386/cpu-apic.c:26-31`). That path was removed upstream in QEMU 8.0
(`docs/about/removed-features.rst:1052-1057`: "`-M kernel-irqchip=off` cannot
be used on KVM if the CPU model includes a local APIC"). Measured on both
builds here, in three spellings and on `q35` and `pc`. Only `split` is
accepted (`kernel-irqchip-off-refusal.txt`). **A Linux user cannot enter the
state in which the hang was observed.**

**LIKELY, NOT PROVEN: that the defect is WHPX's, not the userspace APIC
path's.** The two were not separated by experiment, because the cell that
would separate them (KVM with a userspace APIC) cannot be run. TCG uses the
same userspace `apic` device as WHPX with `kernel-irqchip=off`, so a TCG trial
would discriminate. **It was not run.**

**What follows from the proven part alone:** the Windows reboot watchdog has
no work to do on Linux. It runs there today (finding 38). **Recommended:
scope it to WHPX hosts. Not done in this pass.**

**Limits.**
- One host, one CPU model, one kernel (7.0, newer than most QEMU testing).
- Only the 20's base `q35 -cpu Westmere` configuration ran raw, not the
  four-configuration matrix or the `-smp 1` arm. The Kurukuru arm covers the
  engine's i440fx + `hpet=off` + `rtc=localtime` line.
- The 11.1.1 comparison is against a WHPX 10/10 whose disk state is
  unrecorded, so the template and ISO cells are compared with it as the best
  available reading, not as a matched protocol.
- The WHPX control was not re-run in the same period.

### Q6 results: the browser console works

**Setup.**
- **Harness:** `tools/console_probe.py`, whose header has the re-run command.
  It drives headless Chromium 156.0.8078.4 through Playwright, from a venv
  kept apart from the backend's.
- **The run:** sign in to the real dashboard on 127.0.0.1:7842, open svc's
  console (Ubuntu, std VGA text mode), and wait for "Connected".
- **Screenshots:** S1 after 5 s, S2 10 s later with no input, then click the
  display and press Enter twice (S3), then type `kurukuru-q6-probe` (S4).
- **Comparison:** pixels changed between consecutive screenshots, as a
  fraction of the 736,000 in each.
- **Two runs:** one ending with a clean page close, one by killing the
  browser.

| | clean close | browser killed |
|---|---|---|
| Page load → "Connected" | **209 ms** | **208 ms** |
| S1→S2, nothing typed (**the floor**) | **8.70e-5**: 64 px, a 16×4 box, the blinking cursor | **8.70e-5**: 64 px, 16×4 |
| S2→S3, Enter twice | **2.44e-3** (28× the floor) | **1.35e-3** (15×) |
| S3→S4, typed | **2.31e-3** (27×) | **5.19e-3** (60×) |
| WebSocket frames at S4 (sent / received) | 120 / 75 | 117 / 72 |
| New lines in svc's `qemu-process.log` | 0 | 0 |
| Evidence, `/srv/kurukuru/logs/q6/` | `20261019T211607-svc-clean` | `20261019T211830-svc-kill` |

**Reading it.** The floor is the cursor and nothing else, measured rather than
assumed: the same 16×4 box in both runs. Every input step changed at least 15
times that, and the bounding boxes sit where the prompt and the typed text
are. The S4 screenshots were looked at as well as counted.
- **Clean run:** `svc login: kurukuru-q6-probe`.
- **Killed run:** the clean run's text was still at the login prompt, so
  this run's Enter submitted it. The first five typed characters landed at the
  resulting `Password:` prompt (`kuruk`, then `Login incorrect`), and the rest
  at the next prompt (`uru-q6-probe`).

All 17 characters arrived, in order, in both runs. The console works end to
end from a real browser, through the ticketed WebSocket, on KVM.

**Before those two runs, two that did not measure:**
- `…-no-such-vm-clean`: the harness's own lookup of a name that does not
  exist, refused as designed.
- `…-svc-clean` (21:15:29): opened a deep link with an id that matched
  nothing. The dashboard showed the instance list and no error, and the
  console never connected (`no-connect-page.png`). That is finding 36.

**Not tested:**
- a headed browser;
- Firefox (or anything but Chromium);
- keyboard layouts other than US;
- Ctrl+Alt+Del;
- fullscreen;
- reconnect after a dropped connection.

**Two cosmetic notes, not numbered:**
- The clean close is reported to the page as WebSocket **1005** (no status
  code) rather than the backend's 1000 (`events.tsv` of the clean run).
- The deep-link comment at `frontend/src/App.tsx:67` still says `iaas
  console`.

### Found by running

27. **Start refuses a free port after a stop: a TIME_WAIT false positive** —
    **breaks** — *shipped in 0.1.5 (DECISIONS #76); **fixed for 0.2.0, DECISIONS #80***. `is_port_free` binds *without*
    `SO_REUSEADDR`. On Linux, a TCP connection that was open on a VM's forwarded
    port when QEMU exited leaves a `TIME_WAIT` socket whose local port is that
    forward, for 60 s. A plain bind then fails with `EADDRINUSE`, so `start`
    reports "pinned SSH port 2201 is in use by another process" and the
    instance enters **Error**, until the reconciler corrects it to Stopped. QEMU
    itself binds the port fine during that window, because its POSIX listen
    sockets set `SO_REUSEADDR`. Measured: an SSH session held across `stop`
    reproduces it every time. In ordinary use, a completed `kurukuru ssh …
    whoami` then `stop` left the port un-bindable for **42–58 s in 6 of 10
    stops**. The earlier claim in this document, that the probe "binds exactly
    what QEMU will bind — same options", is false on Linux. Part B never had an
    SSH session open across a stop. Not KVM-related.

    **It is in the released 0.1.5, and it is not a Linux code path.**
    `engines/ports.py` and `QemuEngine.start_instance` are byte-identical
    between `v0.1.5` and `HEAD`, with no platform branch. 0.1.5 is on PyPI, and
    INSTALL-LINUX recommends `pipx install kurukuru`, so a Linux user of the
    released version meets it today. The same restart path also carries the
    reboot watchdog's recovery. Windows has already hit a version of it:
    DECISIONS #57 records `restart_instance()` failing twice with "port in use"
    after a force-kill, fixed by `wait_for_port_free`'s 5 s retry. That window
    was measured with a bare listener and no connections, and it is shorter
    than 5 s. A TIME_WAIT lasts 60 s on Linux, so the retry does not cover it.
    **Unmeasured: whether a Windows TIME_WAIT blocks a plain bind at all.**
    `/srv/kurukuru/phase19/timewait_bind.py` (stdlib only) answers that on any
    host. On Linux it gives: refused for 60 s whatever the listener's options;
    an `SO_REUSEADDR` probe gets through only when the listener also set
    `SO_REUSEADDR`, which QEMU's does on POSIX. So the proposed fix holds for
    QEMU on Linux, and it relies on that listener option.
28. **`launch --accel` help lists "auto, whpx or tcg"** — cosmetic — *fixed for 0.2.0*.
    The API has accepted `kvm` (and `hvf`) since finding 9; the CLI help never
    learnt it.
29. **`doctor` named the group as the reason KVM worked** — ~~cosmetic~~
    **degrades**, re-graded on Q5's evidence — *fixed in the working tree*
    (DECISIONS #75), **not in any release**. 0.1.5 prints `PASS KVM: /dev/kvm
    usable (group kvm)` whatever granted access (`v0.1.5:
    backend/kurukuru/cli/commands_system.py:502`). It was first graded
    cosmetic. Q5 then showed that the mechanism it hid (ACL or group) decides
    whether new launches work after logout under lingering: they fail in 3.0 s
    with the ACL and succeed with the group. So a wrong line here is a wrong
    answer to the question the user asked.

**Findings 30–39, from Q4–Q6.** Numbered in the order the write-up brief
listed them. Its third item (doctor's group line) is finding 29 above, so it
was re-graded rather than given a second number. Evidence files are under
`/srv/kurukuru/logs/` unless a repository path is given. None is fixed in
Phase 19.

30. **Stopping `kurukuru.service` does not stop its VMs, so the next thing to
    end them is the user manager, by SIGKILL** — **degrades** — *fixed for 0.2.0, DECISIONS #82*.
    - **Each stop of the unit** logged `Unit process N (qemu-system-x86)
      remains running after unit stopped` (`f30-f31-journal.txt`). That is
      `KillMode=process` (`backend/kurukuru/linux_service.py:77`, DECISIONS
      #71), as designed. **A plain restart is safe**, measured: at 21:16:47
      the new backend re-adopted QEMU 108279. Its console bridged, and it
      powered down cleanly over ACPI at 21:17:12 (F30a). So `kurukuru restart`
      and `service install`'s restart do *not* orphan guests, and the upgrade
      path in INSTALL-LINUX is not this finding.
    - **What does kill them** is anything that stops `user@1000.service`.
      Every time, QEMU was SIGKILLed a second later: at logout without
      lingering (23:40:35, F30c), and at **the user-manager restart the
      project itself advises**. INSTALL-LINUX:118-122 and doctor's
      `_RELOGIN` (`backend/kurukuru/cli/commands_system.py:439-445`) tell a
      lingering user to run `sudo systemctl restart user@$(id -u).service`
      after `usermod`. Measured at 23:06:10-11 (F30b), it SIGKILLed the
      running svc.
    - **No step of either path warns that running VMs will be killed.**
31. **Account commands act on whichever store `$KURUKURU_STATE_DIR` names, and
    report success without naming it** — **degrades** — *fixed for 0.2.0: both commands name the store, and refuse one the service does not use*.
    - `auth init` and `auth reset-password` open the database the CLI's own
      settings resolve (`backend/kurukuru/cli/host_admin.py:39-58`), and print
      "Created the owner account …" or "Password reset for …" with no path
      (`backend/kurukuru/cli/commands_auth.py:93,124`).
    - The service's store comes from a unit drop-in
      (`KURUKURU_STATE_DIR=/srv/kurukuru/state`), which an interactive shell
      does not see. So a CLI run without it creates and edits a second store,
      `~/.local/share/kurukuru`, whose `kurukuru.db` was created at 23:13:49.
    - **Meanwhile** the service refused five sign-ins for `owner` (23:13:35 to
      23:16:23, `f30-f31-journal.txt`).
    - **The maintainer saw the contradiction in their terminal:** `auth
      login` rejected the password while `auth reset-password` said "This
      install has no account yet". The journal and the second store's
      timestamps are the preserved half. The CLI output was not captured.
    - **`~/.local/share/kurukuru` on the Phase 19 host is kept on purpose.**
      It is not a stray. It is the second store this finding describes,
      created by the CLI at 23:13:49 on 18 Oct and left as the proof. Do not
      delete it while 31 is open.
32. **On user-manager teardown a guest dies by SIGKILL, never by ACPI** —
    **degrades** — *fixed for 0.2.0, DECISIONS #82*.
    - The project has a stop that does ACPI then force: `system_powerdown`,
      90 s, then SIGTERM (`kk-q4-journal.txt`, and DECISIONS #57).
    - The teardown path never reaches it. The backend's own shutdown leaves
      VMs running by design, and systemd's SIGKILL follows (F30b, F30c).
    - Q5's one `qemu-img check` after a SIGKILL was clean, but that was an
      idle guest.
33. **Restart reports completion from process liveness, not readiness** —
    **degrades** — *fixed for 0.2.0: the log says which of the two was observed*.
    - With no SSH to wait for, `start_instance` times the restart to QMP
      answering (`backend/kurukuru/engines/qemu.py:1209-1214`). So a Windows
      guest logs `restarted in 1.0s` on every restart (`kk-q4-journal.txt`,
      11 times).
    - The same restarts reached a graphical frame 17.0–29.6 s after the API
      returned (`q4/20261019T230936-…-product-restart/summary.json`).
    - The same class as 29: a stand-in reported as the fact.
34. **Every VM attaches to the logged-in desktop's PipeWire and session
    D-Bus** — **degrades** — *fixed for 0.2.0, DECISIONS #81, but **not** with the `-audio none` suggested below*.
    - QEMU is launched with no audio setting. Measured on svc's running QEMU
      (`f6-svc-audio-attachment.txt`): no `-audio` argument,
      `audio-pipewire.so` mapped, and established connections to
      `/run/user/1000/pipewire-0` (pipewire, pid 185990) and
      `/run/user/1000/bus` (dbus-daemon). That ties headless VMs to
      desktop-session services.
    - **The broken-pipe line is a correlation, not an experiment.** svc's log
      line `error id:0 seq:11 res:-32 (Broken pipe): connection error`
      (`q5-A-after.txt`) and the log's mtime, 23:28:25.075, fall in the same
      second as `Stopping pipewire.service` at logout. The message traces to
      QEMU's PipeWire audio backend (`audio/pwaudio.c`).
    - **The clean confirmation, and the test of any fix,** is a throwaway
      instance with audio pinned off, checked for that connection. **Use
      `ss -xp` (or `/proc/<pid>/fd` with `/proc/net/unix`). A socket
      connection does not appear in `/proc/<pid>/maps`.** Maps shows only
      the loaded `audio-pipewire.so` module, which is itself a usable second
      signal.
    - QEMU 10.2.1's own help accepts `-audio [driver=]driver` and lists `none`
      among its drivers (same file). The six raw Q4 cells' recorded command
      lines (60 trials, 10.2.1 and 11.1.1) all carry `-audio none`, and QEMU
      started every time. That records what the binary
      accepts. Whether it detaches a product VM is the confirmation above.
35. **`qemu-process.log` is appended across QEMU processes with no
    timestamps or process markers** — **degrades** (diagnosis) — *fixed for 0.2.0*.
    - It is opened `ab` per spawn (`backend/kurukuru/engines/process.py:86`).
    - svc's log holds two broken-pipe lines. One was already there at arm
      A's baseline (23:27:44, `q5-A-baseline.txt`: "lines: 1"), and one was
      written at arm A's logout. Nothing in the file says which QEMU process
      wrote the first, or when. That is why finding 34's line went
      unattributed for a day.
36. **A console deep link to an unknown instance fails silently** —
    **cosmetic** — *fixed for 0.2.0*.
    - `?console=<id>` is cleared whether or not it matched
      (`frontend/src/App.tsx:76-87`; the comment at 80-82 explains why). The
      user sees the instance list and no message.
    - Observed in Q6 (`q6/20261019T211529-svc-clean/no-connect-page.png`).
37. **The watchdog setting is read only at backend startup** — **cosmetic** —
    *open*.
    - `windows_reboot_watchdog_enabled` decides once, in the lifespan hook,
      whether the loop is started (`backend/kurukuru/main.py:205-214`). So
      changing it needs a backend restart.
    - Measured: the kk-q4 backend started at 21:57:41 without the startup
      line, and only its restart at 23:22:09 logged "Windows reboot watchdog
      every 30s" (`kk-q4-journal.txt`).
    - **The brief proposed that this composes with 30, so that the
      workaround could not be turned off without damaging running VMs. The
      evidence does not support that.** A restart of `kurukuru.service`
      re-adopts running VMs (30, F30a). q4win did die when kk-q4 was
      restarted, but kk-q4 was a `systemd-run` transient unit without
      `KillMode=process`, not the product's unit. Its stop logged no
      "remains running" line. The composition holds only if the restart
      chosen is the user manager's, which is 30's path.
38. **The Windows reboot watchdog runs on Linux/KVM, where it has nothing to
    catch** — **cosmetic** today (it did not fire once in Q4) — *fixed for 0.2.0*.
    - `windows_reboot_watchdog_enabled` defaults to true
      (`backend/kurukuru/config.py:519`), and its start has no host or
      accelerator gate (`main.py:206`). The startup line appears on this host
      (`q5-B-after.txt`).
    - Q4: 90 KVM trials and two real restarts, no hang, and the
      configuration it guards against cannot be entered (Q4's PROVEN part).
      Its named misfire condition, a guest slow rather than stuck, can still
      happen there.
    - **Recommended: scope it to WHPX hosts. Not done.**
39. **A restart issued while Windows is still booting costs about 91 s** —
    *known edge, documented, not a defect*.
    - A guest that is still booting ignores `system_powerdown`. The stop
      waits the full 90 s ACPI grace, then sends SIGTERM (five times in
      `kk-q4-journal.txt`, 23:12:11 to 23:20:57). The API restarts took
      91.3–92.0 s against 9.1–15.2 s for restarts at an idle screen
      (`…-product-restart/summary.json`).
    - In Q4 this was the harness's doing: it began restarts 6–10 before
      Windows had settled.
    - It is the designed backstop DECISIONS #57 already records ("a full
      90s-timeout-then-forced-kill … the designed behaviour"). It is
      recorded here so the next person who sees a 91 s restart knows why.

### Proposals, not made — each awaits the maintainer

- **Finding 27: a constraint on the 0.1.6 fix, correcting what was first
  proposed here.** The first version of this proposal said that setting
  `SO_REUSEADDR` in `is_port_free` would "predict QEMU's own bind". **That was
  wrong as stated.** On Linux an `SO_REUSEADDR` bind gets past a TIME_WAIT
  only if the socket that *left* the TIME_WAIT also had `SO_REUSEADDR`.
  Measured with `timewait_bind.py`: with a plain listener, the probe is
  refused for the full 60 s whatever options the probe sets; with an
  `SO_REUSEADDR` listener, an `SO_REUSEADDR` probe passes immediately. The
  TIME_WAIT sockets here come from QEMU's user-mode forward listener, which
  sets `SO_REUSEADDR` on POSIX (it bound during the window, measured live), so
  the fix works for *this* listener. Whoever makes it must therefore:
  - treat it as mirroring QEMU's listener options, not as a general "is this
    port free" answer. If QEMU, libslirp, or a future forward backend stops
    setting `SO_REUSEADDR`, the probe would say free and QEMU's bind would
    fail;
  - cover QMP and VNC too: they are QEMU chardev/VNC listeners, not slirp,
    and their options must be checked, not assumed;
  - leave Windows alone, where `SO_REUSEADDR` means "steal the port", unless
    the Windows `timewait_bind.py` result shows the same block;
  - test it with a real TIME_WAIT from an `SO_REUSEADDR` listener (probe says
    free), one from a plain listener (probe says taken), and a live listener
    (probe says taken). A test with only the first case would pass against a
    probe that ignores listeners entirely.
- **Forced resolvers (Q7).** Two options: leave the default, which is
  harmless here (5 of 5 launches resolved either way), or make the default
  empty on non-Windows hosts. Evidence for the second is this one host and one
  network, so I recommend leaving it until a second Linux network agrees.
- **Capacity under cgroups (Q8).** Read `memory.max`/`cpu.max` and the
  affinity mask, and cap psutil's figures by them. One measurement, so it is a
  0.2.0 candidate, not a change now.
- **`-cpu host` and the display default.** No change: both are already right
  under KVM on the evidence above.
- **Scope the reboot watchdog to WHPX hosts (finding 38).**
  - This follows from Q4's proven part alone: the configuration it guards
    against cannot be entered under KVM.
  - The watchdog would still start on Windows hosts, where #4410 is
    unfixed.
  - The removal checklist in `reboot_watchdog.py`'s docstring is the list of
    what it touches.
  - A gate needs its own test, and the change is 0.1.6 work. **Not made in
    Phase 19.**
- **A TCG cell, if the LIKELY part of Q4 matters.** TCG with the userspace
  APIC would say whether the hang belongs to WHPX or to that APIC path. It
  is not needed to scope the watchdog.

---
## 0.2.0 on bare metal

The same machine as Phase 19: Ubuntu, KVM, QEMU 10.2.1, Python 3.14.4, on
2026-12-24, at commit `9feacb2`. These are items 1 to 4 of
[LINUX_LAPTOP_TESTS.md](LINUX_LAPTOP_TESTS.md). Item 1 ran at `666a258`,
without its Windows guest step, which has [its own section](#a-windows-guest-at-logout-and-reboot). Predictions were written before items 1, 2 and 4
ran.
Scripts and output are on that machine, in `/srv/kurukuru/logs/0.2.0/` and
`/srv/kurukuru/logs/0.2.0/wheel/`.

| Item | Predicted | Measured | Verdict |
|---|---|---|---|
| 1. Log out with lingering off, two VMs running | fail: killed at 5 s | **Both VMs killed** 5.1 s after the user manager began to stop. Neither log has `reboot: Power down` | **Fail**, one run. Finding 42 |
| 1. Log out with lingering on, two VMs running | pass | Both VMs kept running: same QEMU pids and same guest boot ids before and after. The user manager never stopped | **Pass**, one run |
| 1. Reboot with two VMs running | fail, as the first | **Both VMs powered off** 1.8 s after the user manager began to stop, and both logs end in `reboot: Power down`. The manager still ran out of its 5 s, and Kurukuru's own processes were killed | **VMs clean, prediction wrong**, one run. Not evidence that it is safe |
| 2. Stop, then start at once, with an SSH session open | 10 of 10, though a plain `bind()` would be refused | **10 of 10** on the same port. A plain bind was refused after all ten stops, with 3 to 5 `TIME_WAIT` sockets on the port. Start took 11.3 to 11.6 s | **Pass.** Finding 27's fix holds |
| 3. Install from the wheel | none written | One full run from a pipx install: launch, SSH, browser console, stop, start, snapshot, restore, terminate. No step failed | **Pass**, once |
| 3. The same, as the background service | all pass, 3 of 3 | Every step passed in 3 of 3 runs. A service restart left the VM running, with the same pid, 3 of 3 | **Pass** |
| 4. Desktop audio left alone | no PipeWire or bus connection, no `audio-*` module | None on any of 21 QEMU processes, with PipeWire running on the host | **Pass.** Finding 34's fix holds |

**Item 1** was two real logouts from the desktop, then a reboot. Logging out with
lingering off, the journal, abridged:

```
13:09:51.158  systemd-logind: Session 3 logged out.
13:10:01.177  systemd[1]: Stopping user@1000.service
13:10:01.192  systemd --user: Stopping kurukuru.service
13:10:06.295  user@1000.service: State 'stop-sigterm' timed out. Killing.
13:10:06.295  user@1000.service: Killing process 195203 (qemu-system-x86) with signal SIGKILL.
13:10:06.295  user@1000.service: Killing process 195215 (qemu-system-x86) with signal SIGKILL.
```

- **The request did reach the guests.** Both logs end at `Reached target System
  Power Off`, last written at 13:10:04.8, about 1.5 s before the kill. These were
  idle VMs with 1 GiB; a busy one would have been further from done.
- `qemu-img check` found no errors on either disk. That checks the qcow2
  container, not the guest's filesystem.
- After login the service started by itself and showed both VMs as Stopped at
  its first pass, 2 s after it was ready.
- **The reboot met the same limit and the guests beat it.** The stop began at
  13:26:24.1, both guests were off at 13:26:25.9, and at 13:26:29.3 the manager
  timed out and killed two `kurukuru` processes. The same two VMs had needed more
  than 5 s at the logout, 16 minutes earlier. Why they were quicker is not known.
- **Kurukuru was still running 3.4 s after both VMs were off**, and the line
  item 1 looks for, `User manager is stopping: shut down 2 VM(s)`, is missing
  from the journal in both cases. That was finding 43.
- After the reboot the service started by itself and showed both VMs as Stopped.

**Item 2** was run twice, ten cycles each, and both runs passed. Only the second
is counted. In the first, the script's "session is open" check could match the
ssh command line the CLI prints, and one cycle recorded no open connection at
the stop. The second required a line printed by the guest.

**Item 4** has a control: QEMU with Kurukuru's display arguments but without
`-audiodev none` connected to both PipeWire and the session bus, 3 of 3, and
with it 0 of 3. A first control passed `-nodefaults`, which turns off QEMU's
default audio by itself. It detected nothing and proved nothing.

**Item 3** is the first time a VM has booted under KVM from a pipx install.

- The first launch took 56 s on an empty state directory, including the 580 MB
  base image, whose log line reads `matches Canonical's signed checksum`.
- The console was driven by `tools/console_probe.py` in headless Chromium 156.
  All 17 typed characters arrived in order.
- After the restore, the file written before the snapshot was there and the one
  written after it was not. Terminate left no instance directory and no QEMU
  process.
- That run started the backend with `kurukuru serve`. It was repeated **as the
  systemd service** later the same day: a wheel with the code of `c60256a`, put in
  place by its own `kurukuru service install`, on an empty state directory with
  the base image copied in. Three runs, each with a `systemctl --user restart`
  while the VM was up. The service logged no warning or error.
- `kurukuru service uninstall` then removed the unit, left the keys and other
  files byte-identical and the account in the database, and printed how to undo
  the longer stop limit.
- **Not covered:** a logout or reboot with the pipx install; item 1 used the
  checkout, with the same code. pipx came from PyPI into a private directory, not from apt.

### Found by running

40. **`auth init` refuses a second install made on purpose** — **degrades** —
    *fixed in #8*.
    - Finding 31's fix refuses when the installed service uses another state
      directory. It refuses even when `KURUKURU_STATE_DIR` names the other
      directory explicitly, and there is no way to say it is meant.
    - So a scratch instance, which CONTRIBUTING asks for, cannot get an account
      on a machine whose service sets its own state directory. Item 3 got past
      it by hiding the user manager from that one command.
41. **Two tests read the real installed service** — **breaks the suite** —
    *fixed in #8*.
    - `test_init_refuses_when_an_account_already_exists` and
      `test_reset_password_names_the_store_it_changed` ask systemd for the
      installed service's state directory. They fail on any machine whose
      service sets one, and pass with `systemctl` hidden.

42. **Ubuntu gives the user manager 5 s to stop, not 120** — **breaks** the
    clean shutdown of DECISIONS #82 — *fixed, DECISIONS #89*. Confirmed by a real
    logout, above.
    - With the limit raised, a real reboot passed, once: both guests powered off,
      `User manager is stopping: shut down 2 VM(s)` is in the journal, and the
      user manager stopped by itself in 2.9 s. Under 5 s, so the longer limit was
      not needed.
    - A real logout with it raised passed, once, with one guest made to take 15 s
      to stop: off after 16.0 s, user manager stopped by itself after 16.9 s,
      nothing killed. An earlier try does not count: the
      next login came 9.3 s later, inside the 10 s logind waits before it stops
      the user manager (`UserStopDelaySec`), so nothing was stopped.
    - systemd's own `user@.service` says `TimeoutStopSec=120s`. Ubuntu's systemd
      package ships `/usr/lib/systemd/system/user@.service.d/timeout.conf`, which
      sets 5. `systemctl show user@$(id -u) -p TimeoutStopUSec` prints `5s`.
    - DECISIONS #82 gives guests 75 s inside an assumed 120, and put the 5 s it
      saw under WSL down to WSL. It is more likely this file.
    - The 20 stops of item 2 took 4.3 to 17.4 s. Six took under 5 s.
    - A reboot meets the same limit. In the one run made, both VMs powered off
      before it. That looks like timing: nothing else differed that is known.
    - The limit belongs to a system unit, so changing it needs root: a drop-in
      under `/etc/systemd/system/`, which `service install` now offers to write.
43. **The shutdown helper waited for VMs that had already powered off** —
    **slows** every logout — *fixed, DECISIONS #89*. An exited VM is a zombie
    until the backend, its parent, collects it, and the helper read that as
    running. Two idle guests under KVM, helper run by hand with the
    backend alive: it returned 0 to 1 s after the last VM was off in 4 of 4 runs
    (6.4 to 9.6 s in all), against 31 s after, 2 of 2, without the fix.

### A Windows guest at logout and reboot

Step 4 of item 1, on 2026-12-28 and 29. The same machine, and a source checkout
running as the service: `main` at `836b0f8`, then the fix of #24 on `c4b2b3a`. The
guest was Windows 10 22H2 with 4 vCPUs and 4 GB, installed for this from an answer
file, signed in and idle at its desktop. At each sign-in it wrote its own shutdown
records to the serial port, so "clean" below is what Windows recorded. Output is on
that machine, in `/srv/kurukuru/logs/0.2.0/windows/`.

| | Predicted | Measured |
|---|---|---|
| `kurukuru stop`, display on | clean | Off by itself in 11 to 29 s, 9 of 9. Windows recorded 8 as clean; the first is below |
| `kurukuru stop`, display off | killed at the limit | **Killed after 90 s, 3 of 3.** Finding 44 |
| The same, with the fix | clean, about 16 s | **Clean, 17 to 18 s, 3 of 3** |
| Log out, lingering off, with the fix | clean, under 30 s | **All three VMs off and Windows clean.** User manager stopped by itself after 21.1 s |
| Reboot, lingering on, with the fix | the same | **All three VMs off and Windows clean.** User manager stopped by itself after 19.1 s |

- **The logout and the reboot are one run each**, with two Linux guests beside the
  Windows one and its display off at the start. Both Linux logs end in `reboot: Power
  down`, `qemu-img check` was clean on all three disks, and nothing of Kurukuru's was
  killed.
- **Both needed more than Ubuntu's 5 s**, so without the longer limit of finding 42
  they would have failed.
- **"Off" for Windows is Fast Startup:** it saves its kernel to disk and resumes it
  at the next start. That is its default, and it was left alone.
- **One failure is not explained.** After the first stop following the install,
  Windows could not resume (`0xC0000411`, "a fatal error occurred processing the
  restoration data"), booted in full, and recorded an unexpected shutdown. QEMU had
  exited by itself. A USB CD removed between the stop and the start was suspected and
  ruled out, 0 of 3. It did not happen again.
- The display timeout was shortened from 10 minutes to 1 to save time.
- The install ran in one QEMU process from start to desktop, so both of Setup's
  restarts recovered by themselves again.
- **A locked guest, and one with unsaved work open, are still killed**, 3 of 3 each
  with the fix, by `kurukuru stop`. With nobody signed in it shuts down cleanly, 6 of
  6. The logout and reboot were not tried in those states; they use the same code
  with a shorter wait. Finding 45.
- **Not covered:** Windows Server, and WHPX.

44. **A Windows guest with its display off ignores the first request to shut
    down** — **breaks** the clean shutdown of every idle Windows VM — *fixed in #24,
    DECISIONS #95*. The power button press wakes the display and does nothing else.
    Five seconds later the desktop was back and the guest still up, 3 of 3. A second
    press then shut it down, 3 of 3.
45. **A locked Windows guest ignores every request to shut down**, and one with
    unsaved work open does not finish — **breaks** the clean shutdown, *not fixed*.
    Both are killed when the wait runs out: DECISIONS #95 has the measurements.
    Unlock the guest and save its work, or shut it down from inside, first.
    The QEMU guest agent would solve it, measured below, but Kurukuru does not use
    it yet.

### The QEMU guest agent, for a Windows guest that will not shut down

On 2026-12-29, the same machine and Windows 10 22H2 guest as above, in throwaway
copies started by a test script, not by Kurukuru. **Kurukuru does not use the guest
agent**; this is whether it would help with finding 45. It would.

The agent is a service inside the guest, asked over a virtual serial port. Version
110.2.3 came from `virtio-win-guest-tools.exe`, which also has the driver for that
port. Each run asked it once to shut down (`guest-shutdown`).

| Guest | Result | With the power button only (DECISIONS #95) |
|---|---|---|
| Idle, display off | Off by itself, 3 of 3 (16, 33, 56 s) | Off by itself, 3 of 3 |
| **Locked**, display off | **Off by itself, 3 of 3** (7, 7, 32 s) | Killed, 3 of 3 |
| **Notepad with unsaved text** | **Off by itself, 3 of 3** (16, 18, 55 s) | Killed, 3 of 3 |
| Locked, after two presses and 32 s | Off 7 s after asking, 1 of 1 | |
| Unsaved text, after two presses and 32 s | Off 13 s after asking, 1 of 1 | |

- Windows recorded a clean shutdown every time, with no event 41 or 6008.
- **The unsaved text is lost.** The agent forces programs to close. It is lost today
  too, when the guest is killed; what changes is that Windows shuts down properly.
- **The long times are from three guests stopping at once** on this laptop. With one
  or two, it took 7 to 13 s.
- **The next start is a full boot**, not Fast Startup's quicker resume (boot type 0).
- **Installing it** took 37 s, silently and without a restart, from a 30 MB download.
  It needs an administrator in the guest. Windows reports that installer as not
  signed.
- **Not counted:** one locked run whose script failed before the stop, and one whose
  screenshot did not show the lock screen. Both were replaced.
- **Not covered:** WHPX, Windows Server, Linux guests, and a real logout or reboot.

### Ready-made apps on Linux

On 2026-12-29, the same machine, `main` at `8b75cba`, one app at a time. Each run
launched a new machine, used the app, copied files, stopped and started the machine,
and used the app again. Output is in `/srv/kurukuru/logs/apps-on-linux/`.

| App | Launch to ready | Checked from this computer | Result |
|---|---|---|---|
| `docker` | 176, 235, 237 s | A container runs; Compose is there | 3 of 3 |
| `postgresql` | 194, 202, 207 s | Signs in, rows survive the restart, a wrong password is refused | 3 of 3 |
| `wordpress` | 229, 238, 263 s | The site opens; signing in reaches the admin pages | 3 of 3 **with the fix of finding 46**; without it, none |
| `kubernetes` | 470 s | Node Ready; its API answers with the copied access file | **1 of 1**: run once, for its 280 MB download |

- **The times are mostly download**, at 170 to 660 KB/s, so they say nothing about
  KVM against WHPX.
- A first try with all four at once was abandoned, not counted: the connection had
  dropped to 3 to 25 KB/s.

46. **WordPress's admin address redirected to itself** — **breaks** the app on every
    host — *fixed on `fix/wordpress-admin-loop`*. Apache looked for `index.html`
    first, and the fallback rule answered for it with the front page. Setup reported
    ready because it checked only the sign-in page.

### `kurukuru cp` on Linux

On 2026-12-29, the same machine, `main` at `8b75cba`, two Ubuntu guests under KVM.
Output is in `/srv/kurukuru/logs/apps-on-linux/`. Every check passed, 3 of 3:

- A 50 MB file in and out, byte-identical, and between two guests in two steps.
- Names with a space, a quote, `$`, `;` and accents, one starting with a dash, and
  an empty file. A script kept its executable bit.
- A folder in and out, with a hidden folder and a name with a space inside.
- A file that is missing on either side, a folder without `-r`, a place the login may
  not write, an unknown or stopped machine, and no machine named: each fails with an
  error and a non-zero exit code.

## 0.3.0 on bare metal

The same machine: Ubuntu 26.04.1, kernel 7.0, KVM, QEMU 10.2.1, Python 3.14.4, on
2026-12-29, with `main` at `fb08a0c`, before the version was raised. Scripts and
output are in `/srv/kurukuru/logs/0.3.0/`. [Ready-made apps](#ready-made-apps-on-linux)
and [`kurukuru cp`](#kurukuru-cp-on-linux) have their own sections above.

| Test | Measured | Verdict |
|---|---|---|
| Debian 13 and Fedora 45 guests | SSH, cloud-init, `sudo`, a package installed, a clean stop, a start with the file still there, no failed units. Ready 13 and 15 s after launch once downloaded | **Pass**, one full run each |
| `kurukuru up` with three machines | PostgreSQL on Ubuntu, nginx on Debian, and Fedora. Debian used the database by name, Fedora and this computer opened the web page. The same after `down` and `up`, with the first row still there | **Pass**, one run |
| `up` again, and with a changed setting | Took 0.3 s, same QEMU processes. The changed setting was named and left alone | **Pass** |
| `down --remove` | Refused without an answer (exit 2). With `--yes`, all three gone, and the two machines outside the file untouched | **Pass** |
| `kurukuru events --follow` | Every event once, in order, within a second, including one from while the backend was stopped. `--kind`, one machine, Ctrl-C and an unknown name behave as documented | **Pass**, 3 of 3 **with the fix of finding 47** |
| 0.2.0 from PyPI, upgraded with a VM running | `pipx install --force` of a wheel from `main`, then `kurukuru service install`. Same QEMU process and guest boot, its file and SSH key kept. Stop, snapshot and start worked afterwards. The backend answered 2 to 3 s after the second command | **Pass**, 2 of 2; the second with the fix of finding 47 and a connection held open |

- **Fedora's cloud-init says "Failed to set the hostname"**, on 3 of 5 launches
  looked at. It asks before the service that sets it is up. The name was right in
  every one, so nothing was changed.
- **The first Debian run failed three checks, and they were the test's fault:** it
  did not wait for cloud-init. For a plain launch `--wait` means SSH answers.
- `up` prints "Launching db" for a machine that is already running. Only the wording
  is wrong.
- **Not covered:** any other distribution or computer, ARM, and `up` on more than
  three machines.

47. **The backend refused to start while old connections faded** — **breaks** a
    restart or upgrade for up to a minute — *fixed in #34*. With `events --follow`
    connected at a restart, `serve` took its own leftover connections for another
    program and was down for 67 s. The published 0.2.0 does it too. The same mistake
    as finding 27, in the check for the backend's own port.

## Smaller checks after 0.3.0

The same machine, on 2026-12-29, with the published 0.3.0 code and scratch installs.
Scripts, screenshots and output are in `/srv/kurukuru/logs/item7/`.

| Check | Measured | Verdict |
|---|---|---|
| Signed download on a second network | An empty state directory on a home network. The earlier download (0.2.0, item 3) used another network. 580 MB in about 9 minutes, `matches Canonical's signed checksum`, then the VM ran | **Pass**, one run |
| Console in a headed browser | Chromium 156 and Mozilla's Firefox 162. A line with every US symbol, and Esc, F5, Tab and an arrow key, compared with what the guest's terminal read | **Pass**, 3 of 3 in each |
| German keyboard | With a German keymap in the guest: `zyäöüß-/@\{€<`, right in full. With a US keymap in the guest, keys act by their position, so Z types `y` | **Pass**, 3 of 3 in each |
| Ctrl+Alt+Del button | The guest restarts in 12 to 24 s and the console stays connected | **Pass** in both, Firefox with the fix of finding 48 |
| Fullscreen | Typing works, and Esc leaves fullscreen with the console still open | **Pass**, except finding 49 in Chromium |
| Reconnecting | After a restart of the backend: Chromium 2 of 3, Firefox **0 of 4**. It depends on how fast the backend is back | **Fails**, finding 48. With the fix, 3 of 3 in each |
| Capacity in a container | Docker, limited to 1 GB and 1.5 CPUs: reports 3,915 MB and 4 CPUs | **Fails**, finding 50. With the fix, right |

- **Keys follow their position, not their letter.** The guest needs the same keyboard
  layout as the person typing, as on a real computer.
- **How the browsers were run:** on a virtual display, with real key presses and clicks
  sent to it, not on the desktop. Its simple window manager did not let Firefox go
  fullscreen, so Firefox was told to skip that step. Ubuntu's own Firefox (a snap)
  could not open that display and was not tested.
- The line under the console says "Esc closes the console". That is only so when the
  screen does not have the keyboard. After a click on it, Esc goes to the guest, as it
  should. Only the wording is wrong.
- **Not covered:** other layouts, dead keys, Wayland, LXD, and Podman.

48. **The console gave up at its first retry** — **breaks** reconnecting after a restart
    of the backend — *fixed in #40*. It should try three times over 4.5 s. The first
    try asks for a ticket, and when nothing answered, that error ended it at once with
    "Network Error". The Reconnect button always worked.
49. **The first click after leaving fullscreen was lost** — **degrades** the console, Chromium only,
    every time — *fixed in #40*. noVNC covers the page with an invisible element while
    a button is down, and did not remove it because only the console panel was
    fullscreen. Keys typed after that click were lost too.
50. **Capacity ignored a container's limit** — **breaks** — *fixed in #39*. Q8 predicted
    it from a systemd scope. In Docker, a 1.5 GB VM was allowed in a 1 GB container
    and killed by the kernel when its guest filled 1.2 GB.

## Guiding rule, and where it was applied

The brief's rule was to prefer genuinely portable code over branching, and to
branch only where the platforms really differ.

Branches added: the accelerator candidate (`HOST_ACCELS`), which is a real
platform difference — each OS has exactly one hypervisor interface; and POSIX
liveness and termination, which are real differences in process semantics.

Branches *not* added: the null device, which looked like the most obvious
platform switch in the codebase and turned out to need one hardcoded POSIX
string; and the state directory, where a setting with a preserved default beat
a per-platform default.
