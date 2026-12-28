# tools

Standalone diagnostics and the release build, none of them imported by the
backend. The diagnostics exist because a specific mistake was made without
them; the build script exists because a release has to be reproducible by
somebody who is not its author. All of them live here rather than in a scratch
directory so they cannot drift or be lost.

## build_installer.py

Produces the shipped artefacts from a clean checkout: the built dashboard, the
frozen backend, and a trimmed QEMU bundle with a SHA-256 recorded for every
file.

```
python tools/build_installer.py --check-only          # pre-flight, fast, safe
python tools/build_installer.py --build-root C:/kk-build
```

Two of its checks are worth knowing about, because both guard failures that
have already happened here:

- **The build root is length-checked before anything is built.** Windows' 260
  character limit has broken this project three times, and the symptom is
  always an error naming a file in a dependency nobody was thinking about. The
  refusal carries the arithmetic — how long, what the budget is, how far over —
  because "use a shorter path" is not actionable on its own.
- **Every bundled QEMU file is hashed at collection and re-verified before
  packaging.** Upstream's Windows installer is signed with an expired
  certificate, so the signature is treated as absent; the manifest pins *what
  was tested* instead. It catches a changed byte, a truncation, a missing
  licence text, and a file that appeared without being recorded.

Run them with the backend virtualenv, which already has the one third-party
dependency they use (`pycdlib`, declared in `backend/requirements.txt`):

```
backend/.venv/Scripts/python.exe tools/<tool>.py --help     # Windows
backend/.venv/bin/python tools/<tool>.py --help             # Linux/macOS
```

Tests for both:

```
backend/.venv/Scripts/python.exe -m pytest tools/ -q
```

## `make_icons.py` — the favicon and the installer icon

Rasterises the product mark to the formats a browser tab and Windows need:
`frontend/public/icons/icon-{16,32,48,128,256}.png`, `frontend/public/favicon.ico`,
and a copy at `packaging/windows/kurukuru.ico` where Inno Setup can find it.

```
python tools/make_icons.py            # regenerate
python tools/make_icons.py --check    # fail if regenerating would change anything
```

**Needs Pillow, which is deliberately not a project dependency.** Nothing at
runtime draws these — they are build artefacts, committed, and regenerated only
when the artwork changes. Install it just for the run:

```
backend/.venv/Scripts/python.exe -m pip install --target <scratch> Pillow
PYTHONPATH=<scratch> backend/.venv/Scripts/python.exe tools/make_icons.py
```

`tools/test_icons.py` needs none of that: it reads PNG and ICO headers with
`struct` so the guards still run in a checkout that has never seen Pillow.

Two things it checks that are easy to get wrong:

- **The artwork exists three times** — in the React component, in the SVG
  favicon, and as coordinates here — and nothing but a test can keep the three
  in agreement.
- **The raster ink is a mid grey, not the near-black the dashboard uses.** A
  `.ico` cannot follow a theme, and near-black measures 1.15:1 against the dark
  surface: invisible. The test enforces 3:1 against light, dark, and Explorer's
  dark grey at once. The *SVG* favicon has no such compromise — it carries a
  `prefers-color-scheme` rule and gets full-contrast ink either way.

## `prove_defences.py` — do the defence tests fail when the defence is gone?

Applies each deliberate break to the backend — TrustedHost removed, CORS opened
to every origin, the security headers deleted, the vulnerable Starlette
shadowed in — runs the tests that break must turn red, restores the file, and
fails if any of them passed.

```
python tools/prove_defences.py
python tools/prove_defences.py --only trustedhost cors
python tools/prove_defences.py --list
```

**Run in CI, unlike its neighbour below**, because there is no allowlist to
keep. Its one hand-kept list — the breaks — is checked from the other side by
`test_prove_defences.py`: every test in `backend/tests/test_browser_defences.py`
must be named by some break, so a defence test cannot land unproven, and the
suite fails while any break's text is still in the source.

Judged by name, not by exit code. A break caught by an unrelated test while the
defence test it was meant to prove stays green is reported as unproven.

Breaks are applied to a fresh copy of `backend/kurukuru` and `backend/tests`
in a temporary directory, never to the repository. The first version edited the
tree in place and restored it in a `finally`, which a killed process never
reaches — interrupted, it left `console.py` broken in the checkout. Before
judging a break the tool checks that pytest in the copy imports the copy's
`kurukuru` rather than the editable install, and refuses to report anything if
not. The one break that cannot be an edit — the vulnerable Starlette — is
installed into the temporary directory on `PYTHONPATH`; the venv is never
touched. Each break has a timeout, because a hang proves nothing either. See
DECISIONS #65.

## `find_vacuous_tests.py` — which tests would a failure also satisfy?

Reports tests whose assertions are all satisfied by nothing having happened, so
a crash reads as a pass.

```
python tools/find_vacuous_tests.py
python tools/find_vacuous_tests.py --path backend/tests --quiet
```

**Run deliberately, not in CI.** It always exits 0 and it reports a shape, not
a verdict — a test genuinely *about* absence looks identical from here. Gating
on it would need an allowlist of known-acceptable findings, which is the
hand-maintained list this project has twice been bitten by.

It exists because `test_a_traversal_over_http_falls_through_to_the_app`
asserted only that a secret string was absent from the body. A 500, a 404, an
empty body and a request that was never sent all satisfy that. It was green for
months. What the script then found was more useful than a second test: the same
hole in a *helper*, `test_networks._add`, which returned its response unchecked
so everything built on it inherited the problem.

The judgement it encodes, and the reason its output is short enough to read: a
test that subscripts `response.json()` cannot pass by failing, because an error
body decodes fine and then raises `KeyError` on the index. Without that rule it
reported 15 tests, 7 of them correct.

## `verify_media.py` — is this install ISO sound?

Checks a Windows ISO **along the boot path that will actually execute**, rather
than along the list of files that happen to carry a signature.

An earlier version passed a Windows 10 ISO whose installer could not boot. It
checked a volume label and Authenticode on four PE files — and on the legacy BIOS
path the engine actually uses, three of those four are UEFI-only and never
execute, while the fourth runs after WinPE is already up. The checked set and the
executing set did not intersect at all, so a green result carried no information.
See DECISIONS #34.

So this version labels every component with whether it **executes** on the
selected firmware path, computes its verdict only from those, hashes the
components that cannot be signed (`etfsboot.com` is raw real-mode code with no PE
header) instead of skipping them, and verifies `boot.wim`'s integrity table.

```
python tools/verify_media.py                              # every ISO in ~/.kurukuru/isos
python tools/verify_media.py <iso> --no-hash              # one, skip the slow whole-ISO SHA256
python tools/verify_media.py <iso> --firmware uefi        # judge the UEFI path instead
```

**It still cannot prove an ISO boots**, and it will still pass the known-bad
media, because nothing checkable about that ISO is wrong. What it gives you is
the `boot.wim` hash on the executed path — which is what actually differed
between the media that works and the media that does not.

Note: every piece of genuine Microsoft media tested here ships **without** a WIM
integrity table, so that check reports "not present" rather than passing. The
verification code is exercised by synthetic WIMs in the tests instead.

## `ab_measure.py` — did that change actually do anything?

An alternating-runs harness for guest-boot measurements.

The Windows host used for Phase 13 is **bimodal**: the same QEMU command line
either reaches the Windows Setup language screen in about 21 seconds or pegs both
vCPUs and reaches nothing at all. There is no middle outcome. Three separate
hypotheses were "confirmed" by single runs and later retracted; one configuration
failed three consecutive times and then two single-variable variants of it both
passed on the first try. See DECISIONS #40.

So this tool runs arms **alternating** rather than batched, records host free
memory per run, reports a per-run table in execution order plus a per-arm
distribution, and **refuses to offer a comparison** from fewer than three runs per
arm. It never emits a verdict — a human reads the distribution.

```
python tools/ab_measure.py --runs 3 --cap 240 \
    --iso ~/.kurukuru/isos/Windows10.iso \
    --arm "novnc:" --arm "vnc:-vnc;127.0.0.1:30"
```

Arm syntax is `name:arg;arg;arg` — a semicolon-separated argv fragment appended
to the base command, empty for the control arm. Semicolons rather than commas
because QEMU's own flags use commas *inside* a single argv token (`-device
qemu-xhci,id=xhci` is one token) — a comma-delimited arm spec cannot express
that without shredding it into two bogus tokens, which QEMU then rejects. The
milestone is "the framebuffer shows a rich GUI screen" (more than `--colours`
distinct colours, not predominantly black), which separates a Setup screen from
a boot logo without reading the screen; adjust `--colours` for other guests.

## `reset_measure.py` / `qmp_driver.py` — the upstream `system_reset` hang

Reproduces the QEMU/WHPX defect filed at
https://gitlab.com/qemu-project/qemu/-/issues/4410: an in-process QMP `system_reset` leaves a Windows guest stuck at
SeaBIOS's boot prompt forever, while a fresh QEMU process against the same
disk always boots. See DECISIONS #55 and docs/WINDOWS.md for the full
measurement history (36/36 on two separate QEMU builds: 20 across four
configurations and 6 at `-smp 1` on a template disk, 10 on 11.1.1 with the disk
state unrecorded; none of them this tool's ISO protocol, which hung 3 of 3) and `kurukuru/reboot_watchdog.py` for the workaround this defect
forced.

These two files exist here, not in host-local scratch like this project's
other one-off diagnostics, because a filed upstream report should not depend
on the exact reproduction still existing on whichever machine happened to find
it. **Delete both, and this entry, once the linked upstream issue is fixed**
and this project's minimum QEMU version moves past it — there is nothing else
to clean up.

```
python tools/reset_measure.py --iso <path to a Windows install ISO> --trials 5
```

No completed Windows install is needed — the hang lives at the firmware level,
not in guest OS state. Each trial boots a throwaway disk overlay against the
ISO, waits for a stable graphical frame (Setup's language screen), sends
`system_reset` directly over QMP, and reports whether a new graphical frame
ever appears. On a hang, it also launches a fresh process against the same
disk file to confirm the disk itself is fine — the same control that
separated this defect from a corrupted-disk theory in the original
investigation.

`qmp_driver.py` is the minimal QMP client and screendump/colour-count helpers
`reset_measure.py` needs; it duplicates rather than imports `ab_measure.py`'s
private `Qmp` class, in keeping with the rest of this directory being
independent, standalone scripts.

## `reset_matrix.py` — does the reset hang happen under KVM?

Phase 19's Q4 harness (docs/PORTABILITY.md, "Q4 results"; DECISIONS #78). It
runs `reset_measure.py`'s question as a matrix: QEMU version × guest (a
Windows template disk, the Windows ISO, an Ubuntu control), 10 trials a cell,
each in one long-lived process. It also has an `attach` mode for a VM running
under Kurukuru, a `restart` mode for the product's restart path, and
`--sigstop` to prove the detector calls a hang. The answer was no: 90 of 90
recovered, and KVM refuses the `kernel-irqchip=off` configuration the hang was
seen in. The module docstring has the re-run commands. It also has one
caveat: its `template` subcommand did not build the template that was used.

## `console_probe.py` — does the console work from a real browser?

Phase 19's Q6 harness (docs/PORTABILITY.md, "Q6 results"; DECISIONS #79). It
drives the dashboard in headless Chromium through Playwright, from its own
venv, not the backend's. It types into a real instance's console and measures
the pixel change against a no-input floor. The answer was yes, for headless
Chromium on a US layout. The password comes from
`KURUKURU_CONSOLE_TEST_PASSWORD` and is never written down. The module
docstring has the setup and re-run commands.

## Harness habits learnt the hard way

- **Find QEMU with `ps -o pid=,args= -C qemu-system-x86_64`, never `pgrep -f` /
  `pkill -f`.** In Phase 19 a `-f` pattern matched the agent's own shell
  three times, because the shell's command line contained the pattern, and
  killed it. `-C` matches the executable name. A command line that merely
  mentions QEMU does not match. Then check each pid against the ones you
  started: a long-running VM may share the host.
- **Never let a probe truncate its own output file on re-arm.** Phase 19's
  `probe.sh` opened its output with `>`, so re-running an arm overwrote the
  previous run's only record (PORTABILITY, Q5 results, "Limits").
- **Unset your session's `KURUKURU_*` variables before running the test
  suites.** With `KURUKURU_STATE_DIR` exported, two tests of the default
  layout fail (`tests/test_config_layout.py`). The suite's sandbox does not
  clear that variable. Nothing was written to the store it named.

## `timewait_bind.py` — does a TIME_WAIT stop a bind on this OS?

Measures every combination of listener and probe socket options, on a port with
a confirmed TIME_WAIT and on a live one. Standard library only, takes a second,
runs anywhere. The results for Linux and Windows, and what follows for the port
check, are in DECISIONS #80.

## `update_cloud_config_rules.py` and `compare_cloud_config_check.py`

The first refreshes the rules user-data is checked against from an installed
cloud-init. The second, run on an Ubuntu machine, gives thousands of documents to
both cloud-init's checker and ours and fails if they ever disagree. Run it after
the first, and after changing `user_data_check.py`.

```
PYTHONPATH=backend python3 tools/compare_cloud_config_check.py 5000 1
```
