# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
While the version is `0.x`, breaking changes may land in a minor release; they
will always be listed under **Changed** with the migration path.

Design decisions behind these changes are recorded in
[docs/DECISIONS.md](docs/DECISIONS.md), and what is planned next is in
[docs/ROADMAP.md](docs/ROADMAP.md).

## [Unreleased]

### Fixed

- **The console comes back by itself after a restart of Kurukuru that takes a few
  seconds.** It was meant to try three times, but stopped at the first try when
  nothing answered yet, and showed "Network Error" with a Reconnect button. Now it
  keeps trying for about 15 seconds.
- **The first click after leaving fullscreen in the console reaches the guest again.**
  In Chromium it was lost, and the keys typed after it too.
- **In a container with a memory or CPU limit, Kurukuru now counts the limit** instead
  of the whole computer. Before, it allowed a VM larger than the container, and Linux
  killed that VM as soon as its guest used the memory. Linux only
  ([DECISIONS #100](docs/DECISIONS.md)).

## [0.3.0] — 2026-12-29

### Security

- **`certifi` 2026.10.19 or newer is now required**, for CVE-2026-144304 /
  GHSA-6q48-6c7w-9gw2 / PYSEC-2026-4320: older ones trust a root certificate whose
  intermediate keys were compromised. Kurukuru uses it when it downloads an image.
  The built-in images are also checked by themselves: Ubuntu's against Canonical's
  signature, Debian's and Fedora's against a checksum in Kurukuru.
- Five Starlette advisories fixed only in its 1.x versions still do not reach
  Kurukuru. They were checked again for this release
  ([SECURITY](docs/SECURITY.md)).

### Added

- **Linux is supported: Ubuntu 26.04 with KVM.** Install with pipx, and
  `kurukuru service install` runs it in the background. Tested on one computer; other
  distributions have not been tried
  ([INSTALL-LINUX](docs/INSTALL-LINUX.md), [DECISIONS #99](docs/DECISIONS.md)).
- **Several machines from one file.** Describe them in `kurukuru.yaml`, and
  `kurukuru up` launches them, opens their ports and waits until they are ready.
  They reach each other by name. `kurukuru down` stops them
  ([DECISIONS #98](docs/DECISIONS.md)).
- **Debian 13 and Fedora 45**, beside Ubuntu: pick one in the launch form, or
  `kurukuru launch NAME --image debian`. Each is downloaded by the first launch
  from it and checked against a checksum built into Kurukuru. Ready-made apps
  still need Ubuntu
  ([DECISIONS #96](docs/DECISIONS.md)).
- **Ready-made apps.** Launch a machine with Docker, PostgreSQL, WordPress or a
  small Kubernetes already set up, from the launch form or with `kurukuru launch NAME --app docker`. The instance's
  page and `kurukuru show` say when it is ready, or that it failed, and how to use
  it. `kurukuru apps` lists them
  ([DECISIONS #93](docs/DECISIONS.md)).
- **Mistakes in a cloud-config are found before the VM is launched.** The launch
  form lists them as you type, with line numbers, and `kurukuru check-user-data
  FILE` does the same in a terminal: misspelled settings, wrong types, missing
  fields, and a setting given twice, using cloud-init's own rules. Only
  something that cannot be read at all stops a launch. Finding nothing is not a
  promise that the setup works
  ([DECISIONS #90](docs/DECISIONS.md)).
- **`kurukuru launch --user-data FILE`**, so a cloud-config can be given from the
  terminal. Until now that needed the dashboard or the API.
- **Events as they happen.** `kurukuru events --follow` prints them live, and
  with `--json` one per line for a script; `GET /events/stream` is the same as
  server-sent events. The dashboard uses it, so a change made elsewhere shows at
  once and not at its next refresh
  ([DECISIONS #91](docs/DECISIONS.md)).
- **A plugin for Claude Code** in `plugins/kurukuru`: Claude can create a VM, work
  inside it and remove it
  ([DECISIONS #92](docs/DECISIONS.md)).
- **`kurukuru cp`** copies files into an instance and out of it.

### Fixed

- **Stopping a Windows VM that had been idle killed it instead of shutting it
  down.** Once Windows has turned its display off, after 10 minutes by default, the
  first request only wakes it. It is now asked a second time. Measured on Linux with
  Windows 10. A Windows VM that is **locked**, or has **unsaved work** open, is still
  killed after 90 seconds: shut those down from inside.
- **Machines launched at the same moment could be given the same ports**, and the
  second one failed to boot.
- **On Linux, the service could stay down for a minute after a restart or an
  upgrade**, saying something was already listening on its port. It happened when a
  dashboard or `kurukuru events --follow` was connected at the time. VMs were not
  affected.
- **On Windows, no VM could be launched, or a stopped one started, after Windows
  had set aside the ports Kurukuru uses for SSH**, until the computer was
  restarted. Another port is used instead
  ([DECISIONS #97](docs/DECISIONS.md)).
- **An image download that is cut off carries on from where it stopped**, instead
  of failing the launch and starting from nothing the next time.
- **Machines launched together on a new install each downloaded the base image**,
  into the same file.
- **A date or number that cannot be read in user-data, such as `2026-13-45`, or
  very deep nesting, gave an internal server error.** Each is now refused with
  the reason.
- **Line numbers in user-data errors were too low** when the document started
  with blank lines, and one indented throughout was refused.

## [0.2.0] — 2026-12-24

### Security

- **On Linux, other accounts on the same machine could read Kurukuru's data**,
  where the folders above it allowed that: the database, which holds password
  hashes, and its backups; VM disks and logs; and each VM's setup files, which
  include its user-data. Affects every version up to 0.1.5. The private key and
  the CLI token were always protected, and Windows is not affected. Starting
  this version closes all of it to your account only. **If other people have
  accounts on the machine, change your Kurukuru password, and any password you
  put in user-data.** Copies of the database you made elsewhere are not changed
  (DECISIONS #88).
- The dashboard's `axios` (1.19.0 to 1.23.0) and `js-yaml` (5.2.3 to 5.6.1) are
  updated past their published advisories. None was found to be exploitable
  here: the `axios` ones need Node or a page already compromised, and `js-yaml`
  only reads user-data you type yourself.

### Fixed

- **Starting a VM soon after stopping it no longer fails on Linux** with "in
  use by another process". A connection open when the VM stopped made its port
  look taken for up to a minute. Shipped in 0.1.5; Windows was never affected
  (DECISIONS #80).
- **On Linux, logging out with lingering off, or restarting your user manager,
  now asks running VMs to shut down** instead of killing them outright.
  **Run `kurukuru service install` once after upgrading**, because the change
  is in the service file; `kurukuru service status` says whether yours has it
  (DECISIONS #82).
- **On Ubuntu, VMs can be given time to finish shutting down.** Ubuntu allows
  5 seconds for everything at logout, and VMs were killed because of it.
  `kurukuru service install` now offers to raise that to 120 for your account,
  using `sudo` once. Until you accept, stop your VMs before logging out or
  rebooting (DECISIONS #89).
- **Windows: a port Windows has reserved is reported as reserved**, not as "in
  use by another process". Hyper-V and WSL set ports aside and move them at
  every reboot, so a VM's port can become unavailable with nothing using it.
- `auth init` and `auth reset-password` say which database they changed, and
  refuse when the installed Linux service uses a different one, unless
  `KURUKURU_STATE_DIR` names it for that command.
- VMs stopped while Kurukuru was not running are shown as Stopped within
  seconds of it starting, instead of as Running for 30.
- VMs no longer open the host's audio system (DECISIONS #81).
- A console link to an instance that is not there says so.
- `launch --accel` help lists every accelerator the API accepts.
- `doctor` on Linux names what grants access to `/dev/kvm`, instead of always
  crediting the group (DECISIONS #75).

### Added

- **Install or upgrade on Windows with one command**, given in the README. It
  checks the download before running it, and stops if a VM is running
  (DECISIONS #87).
- **Viewer accounts: they can look at everything and change nothing.** Add one
  in Settings or with `kurukuru auth user add NAME`. A viewer cannot open a
  console or read an instance's user-data. Existing accounts keep full control.
  **Remove viewers before going back to an older version**, which would treat
  them as administrators (DECISIONS #85).
- **The Ubuntu base image is verified before it is used**, against the checksum
  list Canonical signs. An image that does not match is discarded
  (DECISIONS #83). `KURUKURU_QEMU_BASE_IMAGE_VERIFY=false` turns it off.
- **The event log records who asked**: the account, and which API token. Shown
  in the dashboard and by `kurukuru events`, whose ACTOR column is now BY
  (DECISIONS #84).
- **Memory use, in words.** Settings and `doctor` show how much Kurukuru itself
  uses and how much your running VMs use, separately.

### Changed

- The Windows reboot watchdog runs only on Windows hosts (DECISIONS #78).
- `qemu-process.log` marks where each QEMU process begins, with the time and
  its pid.

## [0.1.5] — 2026-10-16

### Added

- **A Linux install path — packaging only; Linux is not claimed as supported.**
  A wheel with the dashboard inside it (`tools/build_wheel.py`), installed
  with pipx; `kurukuru service install | status | uninstall` for a systemd
  *user* service; `kurukuru data remove`, which trashes the data or renames it
  aside and never deletes. **No VM has been booted under KVM from this install
  path.** Checked in CI on Ubuntu as far as a machine without a trustworthy
  hypervisor allows; the open questions are in
  [PORTABILITY.md](docs/PORTABILITY.md). See
  [INSTALL-LINUX.md](docs/INSTALL-LINUX.md) and DECISIONS #69–72.
- **On Linux, state follows the XDG spec for new installs**:
  `~/.local/share/kurukuru` and `~/.config/kurukuru`. An existing
  `~/.kurukuru` keeps being used where it is and is never moved.
- **`doctor` on Linux speaks Linux**: your distribution's QEMU package, the
  kvm group with the exact command and the re-login it needs, which state tree
  is in use, and whether the service will survive logout. No Windows-only
  advice reaches a Linux host; a test holds it to that.
- **A Linux CI job** runs the backend and tools suites on Ubuntu, lists every
  skipped test, and fails if the POSIX-only or qemu-img tests skipped — plus a
  job that installs the wheel with pipx and runs the installed copy.
- **The first release for PyPI.** The release workflow uploads this version
  to PyPI as `kurukuru`, by trusted publishing (no stored token), after the
  Windows build and checksum checks pass and after the maintainer approves.
  It then checks, from a clean machine, that `pipx install kurukuru` installs
  this package: name, version, repository and bytes. INSTALL-LINUX recommends
  that command only once that check has passed. Before the tag, the same jobs
  are rehearsed against TestPyPI. See [RELEASING.md](docs/RELEASING.md) and
  DECISIONS #74.
- **The PyPI wheel carries a verifiable attestation of where it came from.**
  The publish step signs one with Sigstore and records it in the public
  transparency log. It binds the wheel's SHA-256 to this repository, the
  `release.yml` workflow, the exact commit and the workflow run that built and
  uploaded it. Anyone can check it:
  `pipx run pypi-attestations verify pypi --repository https://github.com/Paul-Nwokolo/kurukuru pypi:kurukuru-0.1.5-py3-none-any.whl`.
  It shows which workflow built the file and from which commit. It does not
  say the code is safe, and it is not a reproducible build. **The Windows
  installer carries no such attestation and is still not code-signed**: the
  free signing application was declined for lack of visibility (DECISIONS #64),
  so SmartScreen still warns and Smart App Control still blocks it. A PyPI
  attestation is not a substitute for that, because Windows does not read it.
- **An honest PyPI project page.** It says what Kurukuru is, that Windows users
  want the installer, and that the Linux packaging is complete but unverified
  on real KVM hardware. Windows remains the only OS classifier.
- **The pip/pipx install is tested on Windows too**, since PyPI serves the
  wheel there whether or not anyone intends it. A CI job installs it with pipx,
  serves from it and checks what `doctor` says.

### Changed

- **`doctor` knows how Kurukuru was installed.** On a pip or pipx install on
  Windows, which bundles no QEMU, it no longer says QEMU "ships with Kurukuru"
  or that reinstalling fixes it. It names the installer as the supported route,
  or how to supply QEMU yourself. A QEMU override on such an install is
  reported as a choice rather than a leftover to delete. A Windows host no
  longer gets Linux advice on the accelerator line.

### Fixed

- **The published checksum file now verifies with `sha256sum -c` everywhere.**
  It used to end in a Windows line ending, which some `sha256sum` builds (Git
  for Windows', for one) read as part of the filename and reported as FAILED,
  though the hash was right. Every release build now checks the file on Linux
  before attaching it. 0.1.4's file has been replaced with the corrected one;
  the installer it attests is unchanged. See [DECISIONS.md](docs/DECISIONS.md)
  #68.

## [0.1.4] — 2026-10-07

### Security

- **Starlette 0.46.2 → 0.49.3 (with FastAPI 0.115.12 → 0.120.4), closing
  PYSEC-2026-1942 / CVE-2025-62727 / GHSA-7f5h-v6xp-fcq8.** A crafted `Range`
  header made Starlette's `FileResponse` parse it in quadratic time,
  synchronously, on the event loop. The dashboard's asset route serves files
  through `FileResponse` without authentication, so any page open in the user's
  browser could stall the whole server — every API call and every open console
  — for ~4.7 s per request on the development machine; a `-`-prefixed variant
  crashed the handler with a 500 instead. Both are now answered in about 2 ms.
  PYSEC-2026-1941 (`UploadFile` rollover) closes with it; it was not reachable.

  The upgrade the roadmap expected — a FastAPI major — turned out not to exist:
  FastAPI is still 0.x, and the reachable fix arrives at Starlette 0.49.1,
  which FastAPI admits from 0.120.1. Five advisories fixed only in Starlette
  1.x remain, each unreachable here; the table is in
  [DECISIONS.md](docs/DECISIONS.md) #65. No application code changed.

### Added

- **`kurukuru version` reports the web framework that is actually loaded** —
  FastAPI and Starlette, read from the running code rather than from package
  metadata — so "which Starlette is this?" has an answer you can check on any
  install.

- **Tests that the browser defences refuse things.** With TrustedHost removed,
  CORS opened to every origin, or the security headers gone, the previous suite
  still passed in full, because every test reached the app as a legitimate
  client. `tests/test_browser_defences.py` sends the rebound Host, the
  foreign-origin preflight and the hostile `Range` header, and each test was
  watched to fail with its defence broken.

### Fixed

- **Upgrading now replaces the previous version instead of layering over it —
  and upgrading is what applies the security fix.** Every installer before this
  one copied over the top and removed nothing, so an upgrade left the previous
  version's files in place beside the new ones and which version of a
  dependency actually loaded was not defined by anything. Installing 0.1.4 over
  0.1.2 left 51 of 0.1.2's files behind, among them FastAPI 0.115.12's package
  metadata beside 0.120.4's. The fix above did take effect on that upgrade, but
  because of how the frozen application happens to resolve its files, not
  because anything guaranteed it. The installer now clears the folders it owns
  (`_internal`, `dashboard`, `qemu`) before copying; your data is in
  `~/.kurukuru` and is not touched. Every release build now upgrades over the
  previous published release in CI and checks that the installed files are this
  build's, byte for byte, and that it loads the pinned framework. See
  [DECISIONS.md](docs/DECISIONS.md) #66.

- **`kurukuru.exe` now carries Kurukuru's icon.** Every earlier release shipped
  it with PyInstaller's default icon — the installer, shortcuts and Add/Remove
  Programs had the right one, so the binary that actually runs went unchecked.
  The build now refuses a binary whose embedded icon frames are not
  `packaging/windows/kurukuru.ico`'s. DECISIONS #67 says why this held a
  security release.

- **The test suite no longer writes into your real `~/.kurukuru`.** Two of
  the harness's self-tests proved the isolation guard by creating and
  deleting a file in the real `keys` directory (and, on a machine with no
  install, the directory itself). They now run against a fake home under
  the test's temporary directory, and a check asserts the redirect took.

- **The route-coverage test checked the wrong route for anything registered
  outside `/api`.** It requested the prefixed copy, so FastAPI's own `/docs`
  and `/openapi.json` read as closed when re-enabled. It now requests the path
  the application registered.

## [0.1.3] — 2026-09-25

### Fixed

- **The "also delete your virtual machines?" question now says what it is
  deleting, and no longer destroys it.** It counted nothing: it named the
  directory and listed the kinds of thing in it, which is true and tells you
  nothing about whether Yes costs 200 MB or 200 GB. It now measures the tree
  at the moment of asking and itemises it — VM disks, images, volumes, ISOs,
  the database, and the backups, with a size against each and a total.

  And answering Yes moves the folder to the **Recycle Bin** instead of
  deleting it, so it can be put back; the space returns when the bin is
  emptied. This matters because backups live *inside* the state directory, so
  the one answer that removed it removed every backup too — the only safety
  net the product has, gone exactly when it would be wanted. If the tree is
  too large for the Recycle Bin, nothing is removed and the uninstaller says
  so, rather than silently falling back to a permanent delete.

- **The documentation said no Windows install had ever completed, which stopped
  being true before 0.1.0 shipped.** A Windows 10 install completed end to end
  through the engine and passed a five-item validation scorecard (recorded in
  DECISIONS #57 and `docs/WINDOWS.md`), but the README, `docs/INSTALL.md`, the
  dashboard's launch dialog and the 0.1.0 and 0.1.1 release notes all still said
  otherwise — three of them in the section a reader checks precisely to find out
  whether Windows works.

  All corrected, and scoped rather than upgraded wholesale: Windows 10 installs
  and runs, as **one** completed install rather than a body of evidence, and it
  takes two automatic restarts to work around an upstream QEMU defect. Windows
  Server has *not* completed an install — the dashboard claimed Server was
  "supported", which was never established — and Windows 11 remains impossible.
  The published 0.1.0 and 0.1.1 notes carry dated corrections rather than being
  rewritten, since what they said was true when they shipped.

- **The README now states the code-signing position plainly.** It previously
  said an application to the SignPath Foundation was outstanding; that
  application was declined — on public visibility, not on anything technical —
  so the section says what is true instead: every published artefact is
  unsigned, and on a machine with Smart App Control enforcing Kurukuru will not
  run. See [DECISIONS.md](docs/DECISIONS.md) #64.

- **`kurukuru.exe` had no version resource at all** — blank ProductName,
  blank ProductVersion, blank FileVersion — in 0.1.0, 0.1.1 and 0.1.2 alike,
  because PyInstaller adds none unless it is handed one and this build never
  did. Windows showed an empty Details tab for it, and anything inventorying
  software on a machine saw an anonymous binary. The installer was always
  fine; Inno writes its own from `AppName` and `AppVersion`.

  Nothing looked at it, which is why it survived: the dashboard reports the
  version over HTTP and `kurukuru version` reads installed package metadata.
  Preparing for code signing is what surfaced it — a signing service requires
  a matching ProductName and a consistent ProductVersion on every artifact in
  a release, and an empty field is not a match. Now generated from
  `product.py` at build time, so the frozen executable and the installer
  cannot disagree about what they are.

- **The release installer is now built in CI**, from a QEMU downloaded and
  hash-verified by the build rather than whatever was installed on the
  author's machine. That immediately found six files — `libSvtAv1Enc-3`,
  `libhogweed-6`, `libnettle-8`, `libnfs-14`, `share/linuxboot.bin`,
  `share/multiboot.bin` — which every installer up to and including 0.1.2 has
  bundled beside QEMU 11.1.0. They are leftovers from an older QEMU that a
  newer installer did not remove. The hashes in `qemu-manifest.json` were
  honest; their provenance was "whatever accumulated in that directory". The
  pinned bundle is 180 files to the laptop's 186, every shared file
  byte-identical, and it runs standalone.

  The release job also installs the installer it just built, runs it, and
  uninstalls it — the step that would have caught `auth init`, the unreachable
  bundled QEMU, and the `PATH` entry left behind.

## [0.1.2] — 2026-09-22

> [!IMPORTANT]
> **Smart App Control still blocks Kurukuru. This release explains the block;
> it does not lift it.**
>
> Nothing here is code-signed, so on a clean Windows 11 machine with Smart App
> Control enabled — the default — Windows still refuses to load the bundled
> QEMU, and Kurukuru still will not run. What 0.1.2 changes is that it now says
> so: `kurukuru doctor` reads Smart App Control's state and names it as the
> cause, and the status code is reported in hex with a plain sentence instead
> of as a bare decimal.
>
> The only way to use Kurukuru on such a machine today is to turn Smart App
> Control off (Windows Security → App & browser control), which is a
> machine-wide security setting worth weighing rather than clicking through.
> Code signing is the real fix and is not done yet — see
> [DECISIONS.md #62](docs/DECISIONS.md) for the measurements and the route.

Everything here came from two external installs. Nothing in it was found on
the development machine, and most of it could not have been: the failures are
properties of a *fresh* Windows 11 machine, of an install shape nobody tested,
and of an offline moment nobody staged.

### Fixed

- **Smart App Control blocks the bundled QEMU, and nothing said so.** On a
  clean Windows 11 install, Smart App Control is on by default and refuses any
  program it does not recognise. Kurukuru is not code-signed, so it refuses
  Kurukuru — and all the user saw was an engine reporting unavailable and

  ```
  qemu-system-x86_64.exe --version failed (exit 3236495362)
  ```

  That number is a signed NTSTATUS in decimal, so it does not read as a status
  code at all. It is `0xC0E90002`, `STATUS_SYSTEM_INTEGRITY_POLICY_VIOLATION`
  — Windows' own message for it is "An Application Control policy has blocked
  this file". The user took the decimal to an AI assistant, which converted it
  wrongly and told them to add QEMU to `PATH`: a fix for a problem they did not
  have, on an install whose path resolution was already correct.

  Windows status codes are now reported in hex, with their name and a plain
  sentence about what to do. `kurukuru doctor` reads Smart App Control's state
  and says plainly when it is what is blocking Kurukuru — and, when it is off
  but something still blocked QEMU, says that too, because `0xC0E90002` is also
  what an enterprise policy returns and that one is the administrator's to lift.

- **A launch that failed before reaching the hypervisor had its cause
  overwritten.** Offline, a launch correctly reported that the base image could
  not be downloaded. A minute later the reconciler replaced that with "VM no
  longer exists on the hypervisor" — not merely less useful but false, since
  that VM never existed. A row already in `Error` now keeps the cause it
  recorded; absence is only news for a row that was previously healthy.

- **The offline download failure now leads in plain language.** "Couldn't
  download the Ubuntu base image — check your internet connection", followed by
  the way out (Images → Add image, for a machine with no internet), followed by
  the raw error, which is kept because a bug report needs it. An HTTP error is
  no longer described as a connection problem.

- **The built-in image stayed on "Importing" forever.** Its file is downloaded
  by the *engine*, during a launch, so nothing in the images router ever learned
  it had arrived: the Images page went on showing "Importing" with no virtual
  size while the file sat on disk at full size with an instance running off it.
  The row is now brought up to date after a launch.

- **An unattended uninstall hung forever, or risked deleting your VMs.**
  `unins000.exe /VERYSILENT /SUPPRESSMSGBOXES` does *not* auto-answer the
  "also delete your virtual machines?" prompt — measured, not assumed: the
  dialog appears and waits for a human who by definition is not there, so a
  deployment script or MDM push blocks indefinitely. An unattended uninstall
  now keeps the state directory without asking and records that in the log.
  Whatever a suppressed message box would have returned, nobody's VMs should
  be removed by a run that was told not to ask questions.

- **Uninstall and upgrade hit blocked files.** The backend runs as a logon
  task, so on any machine where Kurukuru has been used it is *running* when its
  own installer starts. The installer and the uninstaller now stop the task and
  end any Kurukuru and QEMU processes before touching a file, and a file that
  still cannot be replaced produces a clear message and no changes at all,
  rather than a partial install that will neither start nor uninstall.

- **Uninstall left a dead `PATH` entry.** Inno appends to `PATH` and has no
  matching removal, so every uninstall since 0.1.0 left an entry pointing at a
  directory that no longer existed — while the docs claimed it was removed. It
  is now removed. Found while verifying the fix above, by noticing that two
  test installs had accumulated two dead entries.

- **The dashboard's "task is running?" hint named a task that has never
  existed** (`KurukuruBackend`; it is `Kurukuru`).

- **`kurukuru auth init` crashed with `NameError: name 'engine' is not
  defined`.** It worked until **`f352a35` ("Stop reading settings at import,
  and stop letting failures pass as successes", 8 Sep 2026)**, which replaced
  `database.py`'s module-level `engine = create_engine(...)` with a lazy PEP
  562 `__getattr__`. That commit shipped in **0.1.0 and 0.1.1**, so the first
  command a new user runs has been broken in both.

  `__getattr__` serves `kurukuru.database.engine` to *importers*. It does not
  serve a bare `engine` written inside a function in that same file: that is a
  global name lookup, and global lookup never consults `__getattr__`. It
  worked wherever some importer had already fetched the attribute, which
  caches it into the module's globals — always true in the backend, where the
  routers fetch it at startup, and never true on the CLI's `auth init` path.

  Verified by running the same code path either side of that commit: its
  parent answers `account_exists() -> False`, the commit itself raises. The
  whole suite was blind to it, because every test imports a router or patches
  the engine directly, so the new test runs in a subprocess that has imported
  nothing else.

- **The test suite failed on a machine that had never run Kurukuru.** The test
  that proves the isolation guard works has to create `~/.kurukuru/keys` so it
  has somewhere to plant a deliberate leak. `mkdir(parents=True)` also creates
  `~/.kurukuru`, and the cleanup removed only the leaf — so the state root
  appeared once and stayed, drifting the fingerprint that same guard compares
  and blaming whichever unrelated test happened to straddle it. Scattered
  teardown errors in the CLI and event suites, reproducible only in a full run
  and only where no real install exists, which is every fresh clone and CI.
  Found while verifying this release, by deleting the directory.

### Changed

- **The default VM user is now `kurukuru`, not `iaas`** — the pre-rename name.
  Done in the order that makes it invisible: the login is now recorded on the
  instance row, every existing row is backfilled with `iaas` (correct for all of
  them, since no release ever shipped another default), cloud-init is fed the
  row's user so the guest and the row agree by construction, and only then does
  the default move. **An instance created before 0.1.2 reports `iaas` and its
  "Copy SSH" command is byte-for-byte what it was.** A clone inherits its
  source's login, because its disk carries the source's accounts.

- **The installer is per-user only.** The "install for me / for all users"
  choice is gone. The state directory, the token's file permissions and the
  logon task all assume one signed-in user, so all-users was an untested shape
  — one a real user picked and got stranded on. An existing all-users install
  is detected and the installer asks for it to be removed first.

- **Settings now says where configuration lives on the build you are running.**
  It used to say "put it in `backend/.env`" and "restart the backend", neither
  of which names anything that exists on an installed machine. An installed
  build reads `%USERPROFILE%\.kurukuru\kurukuru.env`, and the screen says so.

- **A blank `KURUKURU_QEMU_*_BINARY` is now treated as unset**, rather than as
  a binary whose name is the empty string — which is what it used to become,
  breaking resolution completely. This matters because clearing these is
  advice *this project gave*: the obvious spelling, `setx VAR ""`, is rejected
  by Windows as invalid syntax and **leaves the old value untouched**, so
  somebody can follow the instructions, see nothing that reads as an error,
  and still be overridden. The documented way to remove one is now
  `[Environment]::SetEnvironmentVariable("VAR", $null, "User")`.

- **`kurukuru doctor` warns when `KURUKURU_QEMU_SYSTEM_BINARY` or
  `KURUKURU_QEMU_IMG_BINARY` is set**, because an override replaces the
  bundled-QEMU resolution. The 0.1.0 release note told people to set exactly
  these; that workaround is for **0.1.0 only** and on a later build replaces a
  correct answer with a hardcoded path — on an all-users install, with one that
  did not exist. The docs now say so where the workaround appears.

### Added

- **`kurukuru restart`**, and a **Restart Kurukuru** Start Menu entry. Settings
  are read once at startup; an installed user had no terminal, no visible
  process, and no answer but signing out and back in. This is the second user
  who needed one.

- **A configuration file for installed builds**, at
  `%USERPROFILE%\.kurukuru\kurukuru.env`. Environment variables still win over
  it, which is how `KURUKURU_STATE_DIR` has to be set — it decides where the
  file is read from, so it cannot be set inside it.

### Performance

Two probes were being paid for far more often than necessary. Measured on the
reference Windows host, against the bundled QEMU 11.1.0:

| | before | after |
|---|---|---|
| `is_available()`, repeated | ~110 ms and 2 processes **per call** | 2 processes per 5 s window; 200 calls in 0.02 ms |
| acceleration probe, per backend start | 6.13 s | 0.10 s once measured |
| **installed build, start to a healthy `/health`** | **11.15 s** | **1.78 s** |

The last row is the one a user feels, measured on this machine's own installed
0.1.2 by deleting the cache and starting the shipped executable.

The engine availability check was reached by five endpoints, several of them
polled, and a user's log showed `qemu-system-x86_64 --version` starting several
times a second with the dashboard open. It is now cached for five seconds —
short enough that a user who has just fixed the cause sees the engine recover
without restarting anything.

The acceleration probe was 6.13 s of an 8.4 s cold start, and the reason is its
shape: QEMU started with `-S` never exits, so the *timeout* is the success
signal. A working accelerator is the slow answer and a broken one is instant,
so **only a success is cached** — keyed on the binary's identity and version,
cleared when a launch fails, and expiring on its own after two weeks. A host
that gains an accelerator still speeds up by itself, with no cache to find.

And it was being paid more than once per start. Both memos were plain
read-modify-writes, and the endpoints that reach them are polled by the browser
and read by the reconciler's thread — so a single start on a real install
logged **three** "whpx operational" lines: three six-second QEMU processes
racing through the same probe, each finding the on-disk cache empty because
none had finished writing it. Both are now behind a lock, so the first caller
measures and the rest wait for its answer. Caught by reading the log of the
installed build, not by a test.

## [0.1.1] — 2026-09-10

### Fixed

- **The bundled QEMU was unreachable, so a fresh install did nothing.** The
  Windows installer copies a trimmed, hash-verified QEMU into `{app}\qemu`, and
  the README promises nothing else is needed first — "not Python, not QEMU".
  Nothing pointed at it. The installer puts `{app}` on PATH so the `kurukuru`
  command works, but not `{app}\qemu`, and the settings defaulted to the bare
  names `qemu-system-x86_64` and `qemu-img`, which resolve through PATH.

  On a machine that already had QEMU installed this worked, because PATH found
  *that* copy — which is why it survived every test: the bundled binaries were
  never the ones being run. On a fresh machine the engine reported unavailable
  with 25 MB of working QEMU sitting unused beside the executable, and because
  the base image is only fetched while provisioning an instance, it also never
  downloaded. **Anyone installing 0.1.0 without QEMU already present got a
  non-working install.** Found by the first real external install.

  Settings now prefer a QEMU bundled beside the executable and fall back to
  PATH, so a checkout is unaffected and an explicit `KURUKURU_QEMU_*_BINARY`
  still wins over both.

### Changed

- Settings now says "base image downloads on first launch" rather than "base
  image not downloaded yet". The image is fetched the first time an instance
  launches, so on a fresh install the old wording described normal state in the
  language of a fault — to exactly the person hunting for a reason nothing works.

## [0.1.0] — 2026-09-09

First public release. Kurukuru manages QEMU virtual machines on a single
machine, through a web dashboard and a CLI, on Windows and Linux.

### Added

- **Instances.** Create, start, stop, restart and delete VMs from cloud images
  or ISO media. Flavors describe CPU, memory and disk as a named size.
- **Console.** In-browser VNC access to any running guest, authenticated with
  single-use tickets rather than the session cookie.
- **Networking.** User-mode (SLIRP) networking with port forwards you can add
  and remove while an instance runs.
- **Cloud-init.** User-data and SSH key injection for cloud images, with
  generated or imported keypairs.
- **Projects.** A way to group instances, networks and keys for organisation.
- **Storage.** ISO library management and qcow2 disk handling through
  `qemu-img`, with the toolchain verified at startup rather than assumed.
- **Authentication.** Password login, API tokens, CSRF protection, and secrets
  written with an OS-level ACL restricting them to your account.
- **Windows installer.** A signed-by-nobody but self-contained installer that
  bundles the backend, the dashboard and a service wrapper.
- **A warning when hardware acceleration is missing**, printed by `launch`
  itself. The backend already detected this and logged it, but the log is a
  different process from the terminal the user is watching, so the whole
  symptom was a boot that took minutes instead of seconds with nothing said
  and no error string to search for.
- **`kurukuru doctor`.** Reports the toolchain actually resolved — QEMU, the
  accelerator, the state directory and its filesystem — because most problems
  on this kind of tool are environmental.
- **Continuous integration.** Every gate runs on Windows with real QEMU, plus
  the frontend suite and an icon-artwork check, on a machine that is not the
  author's.

### Fixed

Between the first tag and this release, three defects were found by moving the
checks off the development machine. They are listed because they were live:

- **The console failed on every upgraded install.** `POST /console/ticket`
  answered 500 wherever the database predated the `credential_version` column,
  which the additive migrations never covered. Every test passed throughout,
  because tests build their schema with `create_all` and so always had the
  current one.
- **`harden_file` reported a protection it had not applied.** It stripped
  inherited ACEs and assumed that left the file bare. On an administrator
  account — the ordinary case on a personal Windows machine — a new file also
  carries explicit entries from the token's default DACL, so SYSTEM,
  Administrators and OWNER RIGHTS survived while the function returned success.
  The DACL is now emptied explicitly and read back before any claim is made.
- **A route-coverage test asserted a property of the checkout.** It required the
  dashboard's SPA fallback to be registered, which only happens when a built
  bundle is present — so it failed on any tree that had not run `npm run build`.

### Known limitations

Stated here because they are design boundaries, not oversights. The full threat
model is in [docs/SECURITY.md](docs/SECURITY.md).

- **No authorization.** Every authenticated account can do everything. Projects
  organise resources without isolating them.
- **Loopback by default.** Binding beyond `127.0.0.1` exposes the whole API to
  your network. Supported, documented, and your decision.
- **Single machine, single user.** There is no clustering, no remote host
  support, and no multi-tenancy.
- **The installer is unsigned.** Windows SmartScreen will warn on first run.
  See the README for what the warning says and how to proceed.

[0.3.0]: https://github.com/Paul-Nwokolo/kurukuru/releases/tag/v0.3.0
[0.2.0]: https://github.com/Paul-Nwokolo/kurukuru/releases/tag/v0.2.0
[0.1.5]: https://github.com/Paul-Nwokolo/kurukuru/releases/tag/v0.1.5
[0.1.4]: https://github.com/Paul-Nwokolo/kurukuru/releases/tag/v0.1.4
[0.1.3]: https://github.com/Paul-Nwokolo/kurukuru/releases/tag/v0.1.3
[0.1.2]: https://github.com/Paul-Nwokolo/kurukuru/releases/tag/v0.1.2
[0.1.1]: https://github.com/Paul-Nwokolo/kurukuru/releases/tag/v0.1.1
[0.1.0]: https://github.com/Paul-Nwokolo/kurukuru/releases/tag/v0.1.0
