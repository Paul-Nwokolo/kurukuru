# Kurukuru — local cloud infrastructure

[![verify](https://github.com/Paul-Nwokolo/kurukuru/actions/workflows/verify.yml/badge.svg)](https://github.com/Paul-Nwokolo/kurukuru/actions/workflows/verify.yml)

Launch virtual machines on your own computer the way you would in a cloud: pick
a size, get an SSH command back, and forget where it is running. An HTTP API, a
web dashboard and a CLI over the whole VM lifecycle, on top of QEMU — with an
image catalog, cloud-init provisioning, a browser console, and sizing bounded by
what your machine can actually spare.

It is for people who want EC2-shaped workflows without a cloud account, a
monthly bill, or a hypervisor GUI.

![The instances list: two running VMs with their SSH addresses, one stopped](docs/images/dashboard-light.png)

<sub>Light theme above; the dashboard ships with
[dark](docs/images/dashboard.png) too, and follows your system setting by
default.</sub>

**It runs on Windows 10 and 11, and on Ubuntu 26.04 with KVM.** Windows has an
installer. On Ubuntu it is a Python package with a systemd user service, tested on
one computer; [INSTALL-LINUX.md](docs/INSTALL-LINUX.md) lists what was run there.
Other distributions may work and have not been tried. macOS has code paths and
nothing else. See
[Platform support](#platform-support).

**One machine, one owner, and an unsigned installer.** It manages VMs on the
computer it runs on. There is no remote mode, and nothing here is multi-tenant:
the owner controls everything, and any accounts they add can only look. Windows
will warn about the unsigned build the first time you run it, which
[Install](#install) explains before you meet it.

---

## The name

*Kurukuru* is Yoruba for **fog**, or cloud. It seemed like the right word for a
cloud that only exists on your desk.

It is written with its descriptor — *Kurukuru — local cloud infrastructure* —
rather than on its own, and the visual language is deliberately plain. There is
a live Nintendo trademark for "KURUKURU KURURIN" covering video game programs;
a single-host hypervisor control plane is not in that category, and resembling
one would be a cost with no upside.

---

## Install

Open PowerShell and paste this:

```powershell
irm https://raw.githubusercontent.com/Paul-Nwokolo/kurukuru/main/install.ps1 | iex
```

It downloads the latest installer, checks it against its published checksum, and
runs it. [The script](install.ps1) is short; read it first if you like. Or
download `Kurukuru-<version>-Setup.exe` from
[Releases](https://github.com/Paul-Nwokolo/kurukuru/releases) and run it
yourself.

Nothing else is needed first — not Python, not QEMU. It installs into your own
user profile and never asks for an administrator prompt.

> **Windows will warn you** about the downloaded `.exe`. This build is not code-signed, so SmartScreen shows
> *"Windows protected your PC"* with no visible Run button. Click **More info**
> → **Run anyway**. That warning appears for any unsigned executable, which is
> exactly why it is worth saying plainly rather than letting you meet it
> unexplained. [docs/INSTALL.md](docs/INSTALL.md) shows the dialog and what it
> means.

Then open **<http://127.0.0.1:7842>** — or the Start Menu entry.

**Full instructions, including what the installer touches, where your data
lives, how to upgrade and how to uninstall without deleting your VMs:
[docs/INSTALL.md](docs/INSTALL.md).**

---

## First launch

A fresh install has no account, so the first screen creates one. Pick a
username and a password of at least 12 characters — no character rules, because
length is what makes a password hard to guess. That form works only from this
machine and only until an account exists.

Then, from a terminal:

```
kurukuru doctor                 # what Kurukuru found on this host
kurukuru launch web --wait      # a Linux VM; downloads the base image once
kurukuru ssh web                # a shell in it
kurukuru ls                     # what is running
kurukuru rm web                 # and gone
```

The first launch downloads the Ubuntu 24.04 cloud image, about 600 MB, once. Add
`--image debian` or `--image fedora` for Debian 13 or Fedora 45 instead.
Everything after that costs only the difference — instance disks are
copy-on-write overlays, so a new VM is megabytes rather than gigabytes.

Prefer the dashboard? Everything above is there too, plus a browser console
that works even for VMs with no network.

---

## Honest limitations

Read this before you rely on it.

- **Windows 10 guests install and run; Server does not yet.** A Windows 10
  install has completed end to end through the engine and passed a five-item
  validation scorecard. That is *one* completed install, not a reliability
  claim, and it needs a workaround for an upstream QEMU defect on the way
  through — see [Windows guests](#windows-guests). Windows Server has not
  completed an install here. Windows 11 is permanently out of reach on a
  Windows host: it needs TPM 2.0, which QEMU excludes on Windows at build time.
- **No transport encryption.** Plain HTTP on loopback. Beyond this machine,
  credentials and VM framebuffers would cross the wire in the clear — put a
  TLS-terminating proxy in front of it. See [docs/SECURITY.md](docs/SECURITY.md).
- **Two roles only.** The owner controls everything; a viewer sees everything and
  changes nothing. Projects organise resources; they do not isolate them.
- **One host.** No clustering, no remote hypervisors.
- **SQLite, single writer.** Right for one machine, not for a shared service.
- **Unsigned installer.** See [Code signing](#code-signing) below — on a clean
  Windows 11 machine this stops the product running at all, not just warning.

---

## Code signing

**Releases are not code-signed.** Nothing in them is: not the installer, not
`kurukuru.exe`, and not the QEMU binaries bundled beside it.

That has two consequences, and the second is the serious one:

- **SmartScreen warns** on first run — *"Windows protected your PC"*, with the
  Run button behind **More info**. Annoying, and you can proceed.
- **Smart App Control refuses.** It is on by default on a clean Windows 11
  install, and it blocks programs it does not recognise — so Windows will not
  load the bundled QEMU and Kurukuru does not work at all. The status code is
  `0xC0E90002`. `kurukuru doctor` reads Smart App Control's state and says when
  it is the cause. The only way round it today is turning Smart App Control off
  in **Windows Security → App & browser control**, which is a machine-wide
  security setting and worth weighing rather than clicking through.

**Signing is planned, and not in place.** An application to the
[SignPath Foundation](https://signpath.org/), which signs qualifying
open-source projects free, was declined — not on the code or the build, but on
public visibility: they look for stars, forks, contributors, external
references and sustained activity, and invited a reapplication once the project
has broader recognition. That is the plan. Nothing is bought in the meantime.

So the position today is simple, and worth stating without hedging: **every
artefact this project publishes is unsigned, and on a machine with Smart App
Control enforcing, Kurukuru will not run.** Verify downloads by their published
SHA-256. This section will carry the attribution a signing programme requires
if and when one is in place.

The measurements behind all of this — which of the 185 shipped binaries carry a
valid signature today, and which do not — are in
[docs/DECISIONS.md](docs/DECISIONS.md) under decisions 62 and 64.

---

## What works today

### Platform support

| Platform | Status |
|---|---|
| **Windows 11** + Windows Hypervisor Platform | Validated. The reference platform |
| **Ubuntu 24.04** (software emulation) | Validated: install, full VM lifecycle, SSH, console, ISO boot, image import, the CLI, and the test suite all pass |
| **Ubuntu 26.04** + KVM | **Supported.** Tested on one computer, with QEMU 10.2.1: the pipx install as a background service, an upgrade with a VM running, the full VM lifecycle, snapshots and the browser console. From a source checkout: ready-made apps, Debian, Fedora and Windows 10 guests, `kurukuru up`, and logout and reboot. For those last two, accept the [longer limit](docs/INSTALL-LINUX.md#time-for-vms-to-shut-down) `service install` offers |
| **Other Linux distributions** | **Not tested** |
| **macOS / HVF** | **Untested.** Code paths exist; nobody has run them |

The Ubuntu 24.04 run had no hardware virtualization, so its boots took minutes.
Under KVM a VM is up in about 14 seconds. What each run settled and what it found
is in [docs/PORTABILITY.md](docs/PORTABILITY.md).

- **VM lifecycle over HTTP** — `POST /instances` returns 202 immediately and
  provisions in the background; start, stop and terminate follow.
- **Custom sizing, capacity-aware** — CPUs, memory and disk are per-instance
  numbers. Presets (small/medium/large) fill them in. Requests are checked
  against *allocatable* capacity and refused with the arithmetic if they exceed
  it.
- **Cloud-init provisioning** — the orchestrator's SSH key is injected into
  cloud images through a NoCloud seed ISO, so a new instance is SSH-ready.
- **Browser console** — noVNC over a WebSocket bridge in the backend. No
  websockify process.
- **ISO boot** — install an arbitrary OS from an ISO onto a blank disk, through
  the console.
- **Image catalog** — register local qcow2/raw/vmdk/vdi files and launch from
  them. Instance disks are copy-on-write overlays, so a new VM costs megabytes,
  not gigabytes.
- **Reconciliation** — the database holds desired state; a background pass folds
  actual hypervisor state back in, so out-of-band changes show up.
- **A command-line client** — `kurukuru launch`, `ls`, `ssh`, `rm`, `doctor`, with
  `--json` on every read command and a documented exit-code table. See below.
- **SSH key pairs** — import your own or generate one, and choose which go on an
  instance. The orchestrator's key remains the default.
- **Several machines from one file** — describe them in `kurukuru.yaml` and run
  `kurukuru up`. They find each other by name; `kurukuru down` stops them.
- **Ready-made apps** — launch a machine with Docker, PostgreSQL, WordPress or a
  small Kubernetes already set up, and be told when it is ready and how to use it.
- **Custom user-data** — supply your own cloud-config; it is merged with the
  generated one rather than replacing it, so you keep your login. Misspelled
  settings and similar mistakes are pointed out before you launch.
- **Snapshots** — capture a stopped instance's disk and restore it later.
- **Port forwards** — expose any guest port on a host port, added and removed
  live on a running instance.
- **Volumes** — extra disks that outlive the instances they attach to.
  Terminating a VM detaches its volumes and keeps the data.
- **Instance detail view** — one page per instance: access, key pairs,
  snapshots, the user-data it was built with, and what has happened to it.
- **Projects** — group instances, images and key pairs so the dashboard is not
  one flat list. Organisational only: there is no auth, so a project filters a
  view and is never an access boundary.
- **Event log** — an append-only history per instance and across the install.
  Records what the rows cannot: every stop and start rather than the last one,
  every error rather than the most recent, restores (which change no row at
  all), and corrections the reconciler made on its own.

Not built: per-project permissions, multi-host, golden-image capture from a running VM,
bridged and host-only networking (both need elevation or a component this
project does not ship — see DECISIONS #24), live resize, UEFI boot (the
mechanism is measured and the design settled — see DECISIONS #42 — but nothing
consumes it). Snapshots — of an instance or of a volume — require the instance
to be stopped; see [DECISIONS #15](docs/DECISIONS.md) for the measurements
behind that. See [Project status](#project-status).

### Authentication

Every route requires a credential; the exceptions are `/health` and the login
flow, and a test enumerates the application's routes and fails if any other one
answers something other than 401 to an anonymous caller.

```
kurukuru auth init          # once, on the host: creates the owner account
kurukuru auth login         # stores an API token for this machine
kurukuru auth whoami
kurukuru auth token ls|create|rm
```

The browser signs in with a password and gets an httpOnly session cookie plus a
CSRF token. The CLI uses a long-lived API token, kept in a file locked to your
OS user. The console is opened with a single-use ticket bound to one instance
and to the session that minted it.

Creating the first account is a **host-local** operation rather than an HTTP
route, because a public route for it would hand ownership of every VM to
whoever called it first. Requiring filesystem access to the state directory is
strictly stronger — that directory already holds the SSH private key and every
VM disk.

What this does and does not protect, and how to recover a forgotten password,
is in [docs/SECURITY.md](docs/SECURITY.md).

## Requirements (from source)

| Component | Version | Notes |
|---|---|---|
| Python | 3.11+ | Tested on 3.13.7 (Windows), 3.12.3 (Ubuntu 24.04) and 3.14.4 (Ubuntu 26.04) |
| Node.js | 18+ | Tested on 24.15.0. Only needed for the dashboard |
| QEMU | 8.0+ | Tested on 11.1.0 (Windows), 8.2.2 (Ubuntu 24.04) and 10.2.1 (Ubuntu 26.04) |
| Accelerator | WHPX on Windows · KVM on Linux · HVF on macOS | Optional but strongly wanted; without it VMs fall back to software emulation and boot roughly 30× slower |

`qemu-system-x86_64` and `qemu-img` must be on `PATH`, or pointed at explicitly
(see [Configuration](#configuration)).

**Linux prerequisites.** Ubuntu ships none of these by default, and the venv
step fails confusingly without the first:

```bash
sudo apt install python3.12-venv qemu-system-x86 qemu-utils
```

On Fedora/RHEL that is `qemu-kvm` and `qemu-img`; on Arch, `qemu-full`. To use
KVM, the account running the backend must be able to read `/dev/kvm` — add it
to the `kvm` group and log back in. `kurukuru doctor` reports which accelerator was
selected and why.

**Disk:** the Ubuntu base image is ~600 MB, downloaded once on first QEMU
launch. Each instance adds a sparse overlay — a few hundred MB in practice, but
it can grow to the disk size you asked for. Budget a few GB.

**Memory:** 2 GB is held back for the host by default; whatever remains is what
instances can be given.

### Enabling Windows Hypervisor Platform

```powershell
# Elevated PowerShell. Requires a reboot.
Enable-WindowsOptionalFeature -Online -FeatureName HypervisorPlatform -All
```

## Command line

If you live in a terminal, the CLI is the primary interface — the dashboard is
the optional part. Installing the backend as an editable package puts `kurukuru` on
`PATH`:

```bash
pip install -e backend
kurukuru doctor          # checks QEMU, the accelerator, disk, keys — with remedies
kurukuru serve           # run the backend in the foreground
```

```bash
kurukuru launch web-01 --preset small --wait
kurukuru ls
kurukuru ssh web-01 -- uname -a
kurukuru rm web-01 --yes
```

```
NAME    STATUS   ADDRESS         SIZE      SOURCE                    AGE
web-01  Running  127.0.0.1:2200  1c/1G/5G  Ubuntu 24.04 LTS (cloud)  41s
web-02  Running  127.0.0.1:2201  2c/2G/8G  Ubuntu 24.04 LTS (cloud)  18s
```

It is an API client — the same HTTP API the dashboard uses, no privileged path
of its own. `--json` on every read command emits parseable JSON and nothing
else (progress goes to stderr), exit codes distinguish *not found* from
*conflict* from *timed out*, and nothing prompts when stdout is not a terminal.

Full reference: [docs/CLI.md](docs/CLI.md).

### With Claude Code

A [plugin](plugins/kurukuru/README.md) lets Claude create a VM, work inside it and
remove it: "try this install script in a VM first". It needs a version newer than
0.2.0.

```
claude plugin marketplace add Paul-Nwokolo/kurukuru
claude plugin install kurukuru@kurukuru
```

## Running from source

For working *on* Kurukuru. To *use* it, install the release build above —
these steps give you a checkout, not an installed application.


### Backend

```powershell
# PowerShell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn kurukuru.main:app --reload --port 7842
```

```bash
# bash / zsh
cd backend
python3 -m venv .venv           # Ubuntu ships no bare `python`; see prerequisites
source .venv/bin/activate       # Windows Git Bash: source .venv/Scripts/activate
pip install -r requirements.txt
uvicorn kurukuru.main:app --reload --port 7842
```

The API is then on <http://localhost:7842>, with interactive docs at
<http://localhost:7842/api/docs>.

### Frontend

In a second terminal:

```powershell
cd frontend
npm install
npm run dev
```

The dashboard is on <http://localhost:5173>.

### Configuration

Every setting is overridable by environment variable with an `KURUKURU_` prefix, or
by a `.env` file in `backend/`. Copy the annotated template:

```powershell
cp backend/.env.example backend/.env
```

Three things worth knowing about how `.env` is read:

- The prefix is `KURUKURU_`, uppercased — `qemu_dir` becomes `KURUKURU_QEMU_DIR`.
- The file is decoded as `utf-8-sig`, so a UTF-8 BOM (which Windows editors like
  to add) is tolerated.
- Unknown keys are **ignored**, not rejected. Leaving a stale setting behind is
  harmless, but a typo will also be silently ignored — if an override seems to
  have no effect, check the spelling first.

## First launch (from source)

1. Open <http://localhost:5173>. The header shows whether the backend is
   reachable.
2. Click **Launch Instance**. Pick **Quick launch**, give it a name
   (lowercase letters, digits and hyphens; must start with a letter), and pick a
   size. The **Size** row shows live host capacity.
3. Click **Launch**. The row appears as `Pending`, then `Provisioning`, then
   `Running` — typically about 30 seconds with hardware acceleration. The first
   launch on a fresh install is slower because it downloads the base image.
4. **To SSH in:** click the copy icon next to the instance's address. That copies
   a complete command including `-i` and the orchestrator's private key:

   ```
   ssh -i "C:\Users\you\.kurukuru\keys\id_ed25519" -p 2200 kurukuru@127.0.0.1
   ```

   <sub>Instances created before 0.1.2 use `iaas@`, which is the user their
   guests actually have. Copy SSH gives each instance its own, so it is always
   the right one.</sub>

   Paste it into any terminal. QEMU guests are reached through a loopback port
   forward, which is why the port is part of the address.

5. **To use the console:** click **Console** on a running instance. This is the
   only way into ISO instances and images without cloud-init, which get no SSH
   key.

To install an OS from an ISO: drop a `.iso` into `~/.kurukuru/isos/`, then
choose **Install from ISO** in the launch dialog and pick it from the list.

## Troubleshooting

Each of these is a failure that actually happened during development.

### `HypervisorUnavailableError` / "QEMU binary not found"

**On an installed build, do not set these variables.** Kurukuru bundles QEMU
and finds it beside its own executable; an override replaces a resolution that
is already right. If you set `KURUKURU_QEMU_SYSTEM_BINARY` to work around the
0.1.0 bug where nothing pointed at the bundle, **that workaround is for 0.1.0
only** — clear it and let 0.1.1 and later resolve for themselves:

```powershell
[Environment]::SetEnvironmentVariable("KURUKURU_QEMU_SYSTEM_BINARY", $null, "User")
[Environment]::SetEnvironmentVariable("KURUKURU_QEMU_IMG_BINARY",    $null, "User")
```

(Not `setx VAR ""` — Windows rejects that as invalid syntax and leaves the
old value in place, so it looks like it worked and changes nothing.)

then sign out and back in, so the startup task stops inheriting them.
`kurukuru doctor` reports an override that is still in place.

**Running from a checkout**, `qemu-system-x86_64` is not on `PATH`. Either add
it, or point at it directly:

```powershell
$env:KURUKURU_QEMU_SYSTEM_BINARY = "C:\Program Files\qemu\qemu-system-x86_64.exe"
$env:KURUKURU_QEMU_IMG_BINARY    = "C:\Program Files\qemu\qemu-img.exe"
```

`GET /health` reports the engine's own view, including the detected version —
check there first.

### The engine is unavailable and QEMU printed nothing

Run `kurukuru doctor`. If it reports **Smart App Control**, Windows is refusing
to load the bundled QEMU because this build is not code-signed — nothing is
wrong with your install. The log line for it now names the cause; a bare
`exit 3236495362` is from a build before 0.1.2 and is the same thing
(`0xC0E90002`, an application-control block).

### `python -m venv .venv` fails with an `ensurepip` error

Same message, two completely different causes — check which platform you are on
before chasing the wrong one.

**On Linux**, the `python3-venv` package is missing and the error says so:
`apt install python3.12-venv`. (Also note `python` does not exist on Ubuntu —
use `python3`.)

**On Windows**, the checkout is too deep. The 260-character path limit bites
during venv creation, and the error names `ensurepip` rather than the real
cause. Clone somewhere shorter (`C:\src\kurukuru`), or enable long paths:

```powershell
# Elevated PowerShell.
Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem' `
  -Name LongPathsEnabled -Value 1
```

### VMs are extremely slow to boot

Hardware acceleration is not active, so QEMU is emulating in software. Run
`kurukuru doctor`, or check `GET /health`: `accel` will read `tcg` rather than
`whpx`/`kvm`/`hvf`.

- **Windows:** enable Windows Hypervisor Platform (above) and reboot.
- **Linux:** confirm `/dev/kvm` exists and that you can read it — if it is
  missing, the host has no virtualization support, it is disabled in
  firmware, or the machine is itself a VM without nested virt. If it exists but
  is unreadable, add your account to the `kvm` group and log back in.

For scale: a cloud image boots in ~23 s accelerated, and 4–5 minutes emulated on
a 2-core host. If you are stuck on software emulation, raise
`KURUKURU_QEMU_SHUTDOWN_TIMEOUT_SECONDS` too — a graceful stop was measured at 89 s
against the 90 s default, and exceeding it force-kills a guest mid-shutdown.

### The console is black on a cloud image

This is expected on standard graphics with hardware acceleration, and it is not
a bug in the console. QEMU's VGA emulation depends on memory dirty-tracking that
WHPX does not provide, so a guest that stays in **VGA text mode** — notably the
Ubuntu cloud image, which never binds a display driver — renders nothing.

Guests that switch to a framebuffer (any ISO installer worth the name) are
unaffected and render fine.

The fix is to launch with **Modern graphics** (`display: "virtio"`), under
*Advanced* in the launch dialog. The instance row's Console tooltip says this
too. Software emulation also works, but costs far more.

### A launch is refused with a 422 about capacity

The request exceeded what the host can currently allocate. The message contains
the arithmetic, for example:

```
Requested 60000 MB but only 13780 MB allocatable
(2048 MB host reserve, 0 MB committed to running instances).
```

Stop or terminate an instance to free the commitment, ask for less, or lower
`KURUKURU_HOST_RESERVE_MEMORY_BYTES` if you genuinely want to cut into the host's
share. `GET /host/capacity` shows the same numbers.

### An instance is Running but shows no address, marked Degraded

The VM booted but never published an IP after 90 seconds. Usually cloud-init
failed or the guest's network did not come up. Open the console to look, or read
the guest's serial log at:

```
~/.kurukuru/qemu/instances/<name>/qemu.log
```

### Where logs live

- **Backend:** stdout of the `uvicorn` process.
- **Guest serial console:** `~/.kurukuru/qemu/instances/<name>/qemu.log`
- **QEMU's own stderr:** `~/.kurukuru/qemu/instances/<name>/qemu-process.log` —
  this is where a VM that dies instantly explains itself.
- **Instance runtime state:** `~/.kurukuru/qemu/instances/<name>/runtime.json`
  (pinned ports, pid, accelerator, display).

## Project status

Early, and honest about it. It runs real VMs and has been used to do real work.
The short version is under [Honest limitations](#honest-limitations); in full:

- **Single host.** No clustering, no remote hypervisors.
- **Two roles only.** The owner controls everything; a viewer sees everything and
  changes nothing. Projects organise resources without isolating them.
- **No transport encryption.** Plain HTTP: on loopback that is fine, and beyond
  it means credentials and VM framebuffers cross the wire in the clear. Put a
  reverse proxy in front of it and terminate TLS there. See
  [docs/SECURITY.md](docs/SECURITY.md).
- **Supported on Windows and on Ubuntu 26.04 with KVM.** The Ubuntu tests were all on
  one computer. Other distributions have not been tried, and macOS never. (That is the *host*. Windows **guests** are a separate matter — see
  below.)
- **Linux guests are the well-trodden path.** Windows 10 has completed an
  install and passed the post-install scorecard; it is one install rather than a
  body of evidence, and Windows Server has not got there. See
  [Windows guests](#windows-guests).
- **SQLite, single process.** Fine for one machine; not a multi-writer design.

### Windows guests

**Windows 10 installs and runs.** A real Windows 10 install has completed end
to end through `provision_instance` — not a hand-written QEMU command line — to
a normal, logged-in desktop, and then passed a five-item validation scorecard.

Stated precisely, because the difference matters: that is **one** completed
install. It is enough to say Windows 10 works; it is not enough to call it
well-trodden, and this host is bimodal (see the warning below), so treat a
single success the way this project treats any single measurement.

What was verified against the completed guest, each exercised through the API
rather than inferred:

- **Network** — DHCP lease from QEMU's SLIRP gateway, 4/4 ping, 0% loss. The NIC
  comes up as an Intel 82574L with its inbox driver bound and no install step.
- **Volumes** — attached with `set_volumes()`, partitioned and formatted through
  `diskpart`, and still the same letter with an intact marker file after a
  restart.
- **Restart** — `restart_instance()` round-tripped in ~27 s with a graceful ACPI
  stop from an idle desktop.
- **Clone** — `clone_disk()` + `boot_cloned_instance()` produced an
  independently running guest on its own ports, with no shared state.
- **ACPI stop** — both branches seen: the fast graceful stop, and the full 90 s
  timeout followed by a forced kill.

**Expect two automatic restarts during the install, and know why.** QEMU's
`system_reset` under WHPX does not bring a Windows guest back — deterministically,
36/36 trials across two QEMU builds (20 across four configurations and 6 at
`-smp 1` on a dev snapshot, 10 on 11.1.1; [breakdown](docs/WINDOWS.md#the-3636-what-it-is-made-of))
— which is an unreported upstream defect,
now filed as
[qemu#4410](https://gitlab.com/qemu-project/qemu/-/issues/4410). A Windows
install triggers it twice: once at Setup's own internal reboot, and again at
Windows' first-boot OOBE finalisation. Both are recovered by respawning a fresh
QEMU process against the same disk, which is what `kurukuru/reboot_watchdog.py`
exists to do. It is a heuristic workaround for somebody else's bug, and it is
scoped to *every* Windows reboot rather than the installer's, because the defect
proved to be in the reboot mechanism rather than in anything Setup does.

**Windows Server has not completed an install here.** Server 2022 reaches Setup;
the only Server 2025 media on hand is confirmed dead across two hosts and needs
replacing before the question can even be asked. Do not read Windows 10's result
as covering Server.

**Windows 11 is out of reach on a Windows host, permanently.** It requires TPM
2.0, and QEMU excludes TPM emulation on Windows hosts at build time, so no
upgrade adds it.

**Access is the console.** Windows reads none of cloud-init, so it gets no
injected SSH key and no seed — the browser console is the way in until RDP is
enabled inside the guest, which the port-forward preset covers.

**A warning for anyone measuring here:** this host is bimodal — the same command
line either succeeds in seconds or not at all — and three separate hypotheses in
this phase were confirmed and then retracted because of it. Use
`tools/ab_measure.py`, which alternates arms and refuses to draw a comparison
from fewer than three runs each.

Full status, evidence, eliminated hypotheses and the console options:
[docs/WINDOWS.md](docs/WINDOWS.md).

### Known gaps, deliberately deferred

Raised in review, understood, and not done yet. Listed here rather than left in
a comment thread, because a known gap that is not written down is
indistinguishable from one nobody noticed.

- **Reconciling is hard to reach.** Reconciliation is the mechanism that makes
  the dashboard agree with the hypervisor, and it is still a single icon in the
  header that reconciles *everything* — there is no way to ask for one
  instance. What it found is now reported rather than guessed at, the
  in-progress state says so in words, and the background poll pauses while a
  manual reconcile runs so the table cannot change underneath it for an
  unrelated reason. A success message still fades after four seconds; an error
  stays until dismissed. Per-instance reconcile is the part still missing.

Guest-facing surfaces are bound to `127.0.0.1` by design — VNC, QMP and the SSH
port forward — so the console proxy is the only path to a VM's screen. That is a
deliberate invariant with a test guarding it, not an accident of configuration.

### Non-goals

Not a VirtualBox or VMware replacement, not a container runtime, not a
multi-tenant cloud. The target is a single-machine platform with cloud-shaped
ergonomics.

## Documentation

- [INSTALL.md](docs/INSTALL.md) — installing, upgrading, uninstalling, and what the installer touches.
- [INSTALL-LINUX.md](docs/INSTALL-LINUX.md) — the Linux packaging: pipx, the systemd user service, the
  kvm group, where data lives, and exactly what has and has not been verified there.

- [Architecture](docs/ARCHITECTURE.md) — layering, state machine, reconciler,
  QEMU specifics, and how to add an engine.
- [API reference](docs/API.md) — every endpoint, generated against the live
  OpenAPI schema.
- [CLI reference](docs/CLI.md) — install, configuration, every command, the
  exit-code table and the scripting contract.
- [Portability](docs/PORTABILITY.md) — where the code assumed Windows, what was
  fixed, and what was measured on Linux.
- [Windows guests](docs/WINDOWS.md) — status: what is established, what is
  eliminated with evidence, and why no result here is believable from a single
  run.
- [Tools](tools/README.md) — the media checker and the alternating-runs
  measurement harness, and the mistakes that made each necessary.
- [Security](docs/SECURITY.md) — the threat model, what is deliberately not
  protected, and how to recover a password or revoke a token.
- [Decisions](docs/DECISIONS.md) — why things are the way they are.
- [Roadmap](docs/ROADMAP.md) — what is next, and what was considered and set
  aside with the reasoning kept.
- [Contributing](CONTRIBUTING.md) — running the tests and the conventions in use.
- [History](docs/history/) — the phase briefs this was built from.

## License

**Apache-2.0.** Copyright 2026 Paul Nwokolo. See [LICENSE](LICENSE) and
[NOTICE](NOTICE).

Apache rather than MIT for the patent grant: this is virtualisation software,
and the grant means a contributor who later holds a patent over something they
contributed cannot turn it against users. MIT is silent on that.

**QEMU is bundled by the installer and is licensed separately.** It is GPLv2,
and Kurukuru invokes `qemu-system-x86_64` and `qemu-img` as separate processes
— no linking, no headers, no incorporated code — so the two licences do not
reach each other. Distributing its binaries does oblige shipping its licence
text and offering its source, and both are in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). This is a description of the
technical arrangement, not legal advice.
