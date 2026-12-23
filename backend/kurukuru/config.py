"""
Application configuration.

All values can be overridden via environment variables (prefix: KURUKURU_)
or a local `.env` file, e.g.:

    KURUKURU_DATABASE_URL=sqlite:////var/lib/kurukuru/kurukuru.db
    KURUKURU_CORS_ORIGINS=["http://localhost:5173","http://127.0.0.1:5173"]

The prefix was ``IAAS_`` before Phase 16. Those names still work for one
release — see :func:`apply_legacy_env`, which is where the deprecation lives.
"""

from __future__ import annotations

import logging
import sys
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from kurukuru.product import (
    DATABASE_LEAF,
    VERSION,
    ENV_PREFIX,
    PRODUCT_NAME,
    apply_legacy_env,
    default_config_dir,
    default_state_dir,
)

logger = logging.getLogger("kurukuru.config")

#: Root of everything this tool keeps on disk. ``~/.kurukuru`` on Windows and
#: macOS; on Linux, ``$XDG_DATA_HOME/kurukuru`` for a new install and an existing
#: ``~/.kurukuru`` wherever there already is one — never moved for anyone. The
#: policy and its reasoning live in :func:`kurukuru.product.default_state_dir`
#: (DECISIONS #69). ``KURUKURU_STATE_DIR`` still overrides it outright.
#:
#: This moved from ``~/.local-iaas`` in Phase 16. It is the one default whose
#: change *cannot* be made invisible, so it is not made invisible: an existing
#: tree is detected and moved once, loudly, by :mod:`kurukuru.state_migration`.
#: Computed once per process. On Linux the answer depends on whether
#: ``~/.kurukuru`` already exists (DECISIONS #69), and every default below is
#: built from this one value so they cannot disagree with each other.
DEFAULT_STATE_DIR = default_state_dir()


class FlavorSpec(BaseModel):
    """A named starting point for instance sizing.

    Numbers only. These are defaults a user can edit, arithmetic against host
    capacity needs integers, and every consumer formats them for its own
    purpose — the engine for a QEMU command line, the dashboard for a label.
    Carrying pre-formatted strings here once meant two spellings of the same
    size that nothing kept in agreement.
    """

    cpus: int
    memory_mb: int
    disk_gb: int



def bundled_qemu_binary(name: str, base: Path | None = None) -> str | None:
    r"""Absolute path to a QEMU binary shipped beside this executable, if there is one.

    The Windows installer copies a trimmed, hash-verified QEMU into
    ``{app}\qemu`` and the README promises that nothing else is needed first —
    "not Python, not QEMU". Nothing pointed at it. The installer puts ``{app}``
    on PATH so the ``kurukuru`` command works, but not ``{app}\qemu``, and
    these settings defaulted to the bare names ``qemu-system-x86_64`` and
    ``qemu-img``, which resolve through PATH.

    On a machine that already has QEMU installed, PATH finds *that* copy and
    everything works, which is why this survived every test on the development
    machine: the bundled binaries were never the ones being run. On a fresh
    machine there is nothing on PATH to find, so the engine reported
    unavailable with 25 MB of working QEMU sitting unused beside the exe. A
    real first install found it.

    Adding ``{app}\qemu`` to the user's PATH would also have worked and is the
    wrong fix: it would put *these* QEMU binaries ahead of any the user
    installs later, which is the same shadowing that once had this project
    running Multipass's ``qemu-img`` without knowing it. Looking beside our own
    executable affects nothing outside this application.

    Returns None when not frozen or when no bundle is present, so a checkout
    keeps resolving through PATH exactly as before.
    """
    if base is None:
        if not getattr(sys, "frozen", False):
            return None
        base = Path(sys.executable).parent
    candidate = base / "qemu" / f"{name}.exe"
    return str(candidate) if candidate.is_file() else None


def install_kind() -> str:
    """How this copy of Kurukuru was installed, for advice that depends on it.

    ``"installer"``: the frozen Windows build, which bundles QEMU.
    ``"package"``: a wheel installed by pip or pipx, which bundles nothing; PyPI
    serves this to Windows users too, whether or not they meant to get it.
    ``"source"``: a checkout, editable install or not.

    Exists because ``doctor`` used to know only the first and last, and told a
    pipx user on Windows that QEMU "ships with Kurukuru" and that reinstalling
    fixes it — it does neither for a wheel.
    """
    if getattr(sys, "frozen", False):
        return "installer"
    import json
    from importlib.metadata import PackageNotFoundError, distribution

    try:
        dist = distribution("kurukuru")
    except PackageNotFoundError:
        return "source"
    try:
        direct_url = json.loads(dist.read_text("direct_url.json") or "{}")
    except ValueError:
        direct_url = {}
    if (direct_url.get("dir_info") or {}).get("editable"):
        return "source"
    return "package"


def _default_qemu_system() -> str:
    return bundled_qemu_binary("qemu-system-x86_64") or "qemu-system-x86_64"


def _default_qemu_img() -> str:
    return bundled_qemu_binary("qemu-img") or "qemu-img"


#: Where an *installed* build's configuration lives.
#:
#: ``.env`` is resolved against the working directory, which is the right
#: answer in a checkout (``backend/.env``, next to the code) and no answer at
#: all on an installed build: the backend is started by a logon task from a
#: directory the user has never heard of, so there was nowhere for them to put
#: a setting. The Settings screen nonetheless told them to "put it in
#: backend/.env and restart the backend" — two instructions, neither of which
#: named anything that exists on their machine.
#:
#: So a second file is read, beside the database and the VM disks in the state
#: directory, which is the one location an installed user can find and already
#: knows about.
#:
#: **The default location, not ``state_dir``**, and that is not an oversight:
#: ``state_dir`` is itself a setting, so reading the file that might change it
#: from the directory it names is circular. ``KURUKURU_STATE_DIR`` therefore
#: has to be an environment variable, which is what the docs have always said.
#: On Linux with XDG this is ``$XDG_CONFIG_HOME/kurukuru/kurukuru.env``; everywhere
#: the state directory is ``~/.kurukuru``, it is beside the database as before.
CONFIG_FILE = Path(default_config_dir()).expanduser() / "kurukuru.env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        # Both, in increasing priority: the state-directory file an installed
        # user can actually reach, then the checkout's own .env, which a
        # developer expects to win in the directory they are working in.
        # Environment variables still beat both — that is pydantic-settings'
        # own source ordering, not something arranged here.
        env_file=(CONFIG_FILE, ".env"),
        env_file_encoding="utf-8-sig",  # tolerates BOM; plain UTF-8 still works
        extra="ignore",                 # unknown .env keys warn-by-omission, never crash the server
    )

    # --- General ---
    app_name: str = PRODUCT_NAME
    app_version: str = VERSION
    debug: bool = False

    # --- Database ---
    # Rooted in the state directory like every other path, and for the same
    # reason. This used to be ``sqlite:///./kurukuru.db`` — relative to the
    # *current working directory*, so the backend opened a different database
    # depending on where it was started from. Started from `backend/` you got
    # your VMs; started from the repo root you got an empty dashboard and a
    # freshly created second database, with the real rows still sitting in the
    # first one. Nothing was lost, but nothing said so either, and "my
    # instances disappeared" is indistinguishable from data loss while it is
    # happening.
    #
    # Left at this default it follows ``state_dir`` (see ``_apply_state_dir``).
    # Set KURUKURU_DATABASE_URL to put it anywhere, including a CWD-relative path
    # if that is genuinely what you want.
    database_url: str = f"sqlite:///{DEFAULT_STATE_DIR}/{DATABASE_LEAF}"

    # --- Serving ---
    # Loopback, and changing it is a deliberate act with a warning attached.
    # Everything this tool exposes is unauthenticated at the network layer or
    # protected only by a session cookie over plain HTTP: VM consoles, the SSH
    # forwards, the API. Binding a wildcard puts all of it on the LAN.
    host: str = "127.0.0.1"
    # Not 8000. That port is contended enough to be taken on a developer's
    # machine most of the time, and the failure it produces — a backend that
    # exits, or worse, a dashboard talking to somebody else's server — is not
    # worth inheriting for familiarity. 7842 is unassigned by IANA and sits
    # below the ranges Windows and Hyper-V reserve for themselves.
    #
    # A fixed default cannot be guaranteed bindable on Windows in any case: the
    # dynamic port range starts at 1024 on a default install and Hyper-V
    # reserves blocks that move across reboots, so a bind can fail with a
    # *permission* error for a port nothing is listening on. That is why the
    # message on failure matters more than the number — see
    # ``kurukuru.cli.commands_system.serve``.
    port: int = 7842
    # Where the built dashboard is. Empty means "look in the two places it
    # normally is" — beside the package in a frozen build, or frontend/dist in
    # a checkout. Serving no dashboard is a supported state: it is what a
    # developer running against the Vite dev server wants.
    dashboard_dir: str = ""

    # --- CORS ---
    # Empty, and that is the shipped configuration. The dashboard and the API
    # are the same origin now, so there is no cross-origin request to permit
    # and the correct list is the empty one.
    #
    # Development is the exception and is stated explicitly rather than left as
    # a default that production then inherits: running the Vite dev server on
    # 5173 against the backend on another port *is* cross-origin, and needs
    #
    #   KURUKURU_CORS_ORIGINS=["http://localhost:5173","http://127.0.0.1:5173"]
    #
    # which backend/.env.example carries, commented, for exactly that.
    #
    # There is deliberately no origin *regex* escape hatch. One existed for a
    # single session's convenience — Vite takes the next free port when 5173 is
    # busy, and the documented example matched any port on localhost. With no
    # authentication that cost little: the API was open, so CORS was not the
    # thing protecting it. A session cookie changes that completely. Every
    # localhost port is the *same site*, so the cookie is sent to whatever is
    # listening there, and a permissive origin regex plus allow_credentials
    # turns any page served from any local port into a fully authenticated API
    # client. That is precisely the "malicious page on the same machine" Phase
    # 15 exists to shut out, so the hatch is gone rather than narrowed. The fix
    # for a port collision is still to free the port (DECISIONS #45).
    cors_origins: list[str] = []

    # --- Compute engine ---
    # Timeout for short-lived hypervisor tool calls (qemu-img, --version probes).
    # Boot waits use qemu_boot_timeout_seconds instead; these commands should
    # return in milliseconds and a hang means something is wrong.
    #
    # The Multipass settings that used to live here (IAAS_MULTIPASS_BINARY,
    # IAAS_LAUNCH_TIMEOUT_SECONDS) were removed with that engine. Leaving them
    # in a .env is harmless — model_config sets extra="ignore".
    cli_timeout_seconds: int = 30

    # --- Reconciliation ---
    # A hypervisor often reports a VM Running a few seconds before it publishes
    # the guest's address, so the post-launch sync keeps sampling until an IP
    # appears rather than pinning "Running with no IP" onto the row.
    post_launch_ip_timeout_seconds: int = 60
    post_launch_poll_seconds: float = 2.0
    # Background reconcile cadence. The DB is desired state and the hypervisor
    # is the truth; without a recurring pass, any transient miss (or any change
    # made outside the API) persists until someone clicks Refresh. 0 disables.
    reconcile_interval_seconds: int = 30
    # A VM that should have an address but still hasn't published one after
    # this long is not healthy, and saying so beats a green dot that lies.
    degraded_after_seconds: int = 90

    # --- Event log (Phase 11) ---
    # How long an instance's history is kept. Pruned once at startup, by age
    # only: a Terminated instance keeps its events until they age out, because
    # "what happened to the VM that is now gone" is the question the log exists
    # to answer. 0 disables pruning and keeps everything.
    event_retention_days: int = 90

    # --- On-disk layout ---
    # Everything below defaults to a subdirectory of this. Set KURUKURU_STATE_DIR to
    # move all of it at once (an XDG layout on Linux, or a different volume);
    # set any individual directory to place just that one. An explicit
    # directory always wins over the root — see _root_unset_dirs.
    state_dir: str = DEFAULT_STATE_DIR

    # --- Authentication (Phase 15) ---
    # Where the CLI keeps its API token. Under state_dir with everything else,
    # and locked to the owning OS user at write time — see kurukuru.fs_permissions
    # for what that is actually worth on each platform.
    #
    # This is a convenience, not a trust boundary: the token in it is an
    # ordinary API token, revocable like any other. Anyone who can read it could
    # also read the SSH private key and every VM disk sitting beside it.
    auth_token_file: str = f"{DEFAULT_STATE_DIR}/cli-token"

    # --- Database backups (Phase 14) ---
    # A copy of the database is taken automatically immediately before an
    # additive migration changes its shape, and never otherwise — an ordinary
    # startup on a converged database writes nothing, or every restart would
    # leave an identical copy behind.
    #
    # Under state_dir rather than beside the database, so that "the database and
    # everything that protects it" is not one `rm kurukuru.db*` away from being
    # gone, and so a backup is never mistaken for a live sidecar.
    db_backup_dir: str = f"{DEFAULT_STATE_DIR}/backups"
    # How many automatic backups to keep. Older ones are pruned oldest-first
    # after a successful new one. 0 disables pruning and keeps everything.
    db_backup_retention: int = 5

    # --- Cloud-init & SSH access (Phase 4) ---
    # The non-root sudo user created inside every cloud-init guest.
    #
    # **Renamed in 0.1.2, and only after the groundwork that made it safe.**
    # This is not a product string: it is an identity written into a guest's
    # ``/etc/passwd`` at provision time. Until 0.1.2 the row did not record
    # which name it got — ``Instance.ssh_user`` returned *this setting*, live —
    # so changing it would have rewritten the "Copy SSH" command of every
    # instance that already existed into a username its guest had never heard
    # of, failing as "Permission denied (publickey)" and looking like a broken
    # key rather than a wrong user.
    #
    # The rename was therefore done in the order that makes it invisible:
    #
    #   1. ``instances.ssh_user`` became a real column (models.py).
    #   2. The migration backfilled every existing row with "iaas", which is
    #      correct for all of them — no released build ever had another
    #      default (database.py, ``_backfill_instance_ssh_user``).
    #   3. Provisioning writes the row's user and feeds cloud-init from it, so
    #      the guest and the row agree by construction.
    #   4. Only then, this line.
    #
    # An instance created before 0.1.2 still reports "iaas" and its SSH command
    # is byte-for-byte what it was. New instances get "kurukuru". Changing this
    # setting now affects only instances created after the change, which is the
    # behaviour it always appeared to have.
    default_vm_user: str = "kurukuru"
    # Orchestrator keypair location. "~" is expanded at use-time in ssh_keys.py.
    ssh_key_dir: str = f"{DEFAULT_STATE_DIR}/keys"
    # Per-instance cloud-init YAML is rendered here, then deleted after launch.
    cloud_init_dir: str = f"{DEFAULT_STATE_DIR}/cloud-init"
    ssh_keygen_binary: str = "ssh-keygen"  # Windows 10+ ships OpenSSH on PATH

    # --- QEMU engine (Phase 5) ---
    # Working tree: <qemu_dir>/base-images/<image>  and  <qemu_dir>/instances/<name>/
    qemu_dir: str = f"{DEFAULT_STATE_DIR}/qemu"
    # Resolved when Settings is constructed, not at import: prefers the QEMU
    # the installer bundled beside this executable, falls back to PATH.
    # An explicit KURUKURU_QEMU_*_BINARY still wins over both.
    qemu_system_binary: str = Field(default_factory=_default_qemu_system)
    qemu_img_binary: str = Field(default_factory=_default_qemu_img)

    @field_validator("qemu_system_binary", "qemu_img_binary", mode="before")
    @classmethod
    def _blank_override_means_unset(cls, value: object, info: ValidationInfo) -> object:
        """An empty override is a *cleared* one, not a binary named "".

        People do clear these, and 0.1.0's release note is the reason: it told
        anyone on that version to set them, and the advice has been wrong since
        0.1.1. So "how do I undo it" is a question this product created and has
        to answer well.

        Windows makes it easy to get wrong. ``setx VAR ""`` — the obvious
        spelling, and the one this project's own documentation gave until
        0.1.2 — is rejected as invalid syntax and leaves the previous value
        completely untouched, so somebody can follow the instructions, see no
        error worth noticing, and still be overridden. The spelling that works
        is ``[Environment]::SetEnvironmentVariable("VAR", $null, "User")``.

        And an empty value, however it arises — the System Properties dialog
        with a cleared box, a launcher exporting an unset variable — used to
        land here as ``""``. Which is not "use the default": it is a path that
        cannot resolve, so the engine reported unavailable and ``doctor`` said
        an override pointed at nothing. Blank is the clearest possible way of
        saying "I do not want to override this", so it is honoured as that.
        """
        if isinstance(value, str) and not value.strip():
            # The default is produced here rather than by returning None:
            # pydantic validates None against `str` and rejects it, so the
            # field's own default_factory is never reached from a validator.
            defaults = {
                "qemu_system_binary": _default_qemu_system,
                "qemu_img_binary": _default_qemu_img,
            }
            return defaults[info.field_name]()
        return value
    # Official Ubuntu 24.04 LTS cloud image (qcow2, cloud-init preinstalled).
    qemu_base_image_url: str = (
        "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"
    )
    qemu_base_image_name: str = "noble-server-cloudimg-amd64.img"
    # Check the download against the checksum list Canonical signs. Applies to
    # cloud-images.ubuntu.com only: another host's images are not signed by the
    # keys this ships with. Turn it off only if Canonical has changed its key
    # and no release of Kurukuru has caught up yet.
    qemu_base_image_verify: bool = True
    # Guest CPU model. Empty means "pick one that works for the accelerator in
    # use" — see QemuEngine.cpu_model(); set this to override.
    qemu_cpu_model: str = ""
    qemu_download_timeout_seconds: int = 1800  # ~600 MB over a slow link

    # --- Known-good QEMU range (Phase 13) ---
    # Version *awareness*, not version chasing. Nothing here downloads,
    # upgrades or replaces a binary: for packaging we pin and bundle a tested
    # QEMU, and an application that rewrites system binaries is a security and
    # support problem we do not want. These two values only decide whether the
    # dashboard says "tested" or "outside the tested range".
    #
    # The minimum is a real floor: q35 defaults, `-accel` syntax and the device
    # names used here all predate it comfortably, but older builds start
    # missing things in ways that surface as confusing device errors.
    qemu_version_min: str = "8.0.0"
    # The newest version actually exercised against this code. Bump it when a
    # release has been through the suite and a live launch — not when one ships.
    #
    # 11.1.0 here is the development snapshot `v11.1.0-12130-ge470268ff4`, which
    # has been through the suite and a live launch on the Windows host. It is
    # deliberately recorded as a version anyway: `status` reports "prerelease"
    # from the build string rather than this number, so the range stays a
    # statement about released versions while the snapshot still gets flagged
    # as uninstallable by anyone else. See DECISIONS "QEMU version awareness".
    qemu_version_max_tested: str = "11.1.0"
    # Resolvers handed to QEMU guests via the NoCloud network-config. QEMU's
    # user-mode DNS proxy (10.0.2.3) is unreliable on Windows — it NXDOMAINs
    # every lookup while NAT itself works — so guests are pointed at real
    # resolvers instead. Empty list = keep whatever DHCP/SLIRP supplies.
    qemu_guest_nameservers: list[str] = ["1.1.1.1", "8.8.8.8"]
    # How long provision/start wait for the guest's SSH port to answer.
    qemu_boot_timeout_seconds: int = 600
    # How long a snapshot create/restore, or a clone's `qemu-img convert`, may
    # take. Independent of the boot timeout: these are disk operations whose
    # cost scales with how much data actually has to move, not with how long
    # a guest takes to start. Measured, not guessed: cloning a real Windows
    # install (~14 GB actually used) took ~17 minutes on ordinary disk
    # throughput and hit the previous 900s (15 min) default right at the
    # finish line — DECISIONS #58. At roughly 1.2 min/GB, this project's own
    # `windows` flavor preset (40 GB) could plausibly use the full disk over
    # time, which alone is ~48 minutes; 5400s (90 min) leaves real headroom
    # above that, not just above the one measurement.
    qemu_snapshot_timeout_seconds: int = 5400
    # Grace period for system_powerdown before the process is killed.
    qemu_shutdown_timeout_seconds: int = 90
    # How long start_instance waits for a just-force-killed process's own
    # pinned ports to actually become bindable again. Measured, not guessed:
    # forcing the exact race (bind a port in a child process, TerminateProcess
    # it, then hammer-rebind with no delay) shows the OS can still refuse a
    # bind for a short window after the process is confirmed dead by
    # pid_alive() — a lightweight test process cleared it within ~2ms every
    # time tried, and a real QEMU process (many more sockets and handles to
    # tear down) was observed taking noticeably longer during a live restart.
    # A single is_port_free() check right after `_force_off` cannot tell that
    # transient window apart from a genuinely different process now owning the
    # port, and restart_instance() failing on the former is exactly the
    # scenario reboot_watchdog.py exists to recover from — see its module
    # docstring. Retrying for a short, bounded window resolves the transient
    # case without meaningfully delaying detection of a real conflict, which
    # still fails after this many seconds.
    qemu_port_release_timeout_seconds: float = 5.0
    # Host port pools. Ports are bind-probed and then pinned to the instance for
    # its whole life so "Copy SSH" keeps working across stop/start.
    qemu_ssh_port_min: int = 2200
    qemu_ssh_port_max: int = 2299
    qemu_qmp_port_min: int = 4400
    qemu_qmp_port_max: int = 4499
    # VNC display N listens on 5900+N; the pool is expressed in real port numbers.
    qemu_vnc_port_min: int = 5900
    qemu_vnc_port_max: int = 5999

    # --- Image import from a URL (Phase 13) ---
    # A hard ceiling on a fetched image. Downloading an arbitrary URL onto the
    # backend's disk is the one place a caller can consume unbounded space, and
    # a cloud image that is genuinely larger than this is unusual enough to be
    # worth an explicit override.
    image_fetch_max_bytes: int = 16 * 1024**3  # 16 GB
    image_fetch_timeout_seconds: int = 3600

    # --- Boot media & images (Phase 6) ---
    # Drop .iso files here by hand; there is no upload endpoint (a local-first
    # tool shouldn't push multi-GB installers through the browser).
    iso_dir: str = f"{DEFAULT_STATE_DIR}/isos"

    # --- Sizing presets (one-click starting points, not limits) ---
    flavors: dict[str, FlavorSpec] = {
        "small": FlavorSpec(cpus=1, memory_mb=1024, disk_gb=5),
        "medium": FlavorSpec(cpus=2, memory_mb=2048, disk_gb=10),
        "large": FlavorSpec(cpus=4, memory_mb=4096, disk_gb=20),
        # A Windows guest sized to actually finish installing and still have
        # room afterwards. Every Linux preset is below the Windows floor, so
        # without this a Windows launch has nothing sensible to start from.
        "windows": FlavorSpec(cpus=2, memory_mb=4096, disk_gb=40),
    }

    # --- Host capacity ---
    # Held back for the host OS so a launch can't drive the machine into swap.
    host_reserve_memory_bytes: int = 2 * 1024**3
    # vCPUs timeshare, so handing out more than the host has is normal and safe;
    # a single VM is still capped at the real core count.
    cpu_oversubscribe_factor: float = 2.0
    # Dashboard polling would otherwise call psutil several times a second.
    capacity_cache_seconds: float = 3.0
    # Floors below which a guest is not worth booting.
    min_instance_cpus: int = 1
    min_instance_memory_mb: int = 512
    min_instance_disk_gb: int = 1

    # --- Windows guests (Phase 13) ---
    # Windows will not install below these, so a request under them is not a
    # slow VM, it is a failed install discovered forty minutes in. Set to admit
    # the *smallest* supported target rather than the comfortable one: Windows
    # Server Core and Windows 10 both fit here, and the recommended starting
    # point is the "windows" preset below, which is roomier.
    #
    # Windows 11 asks for more again (4 GB / 64 GB) — and cannot be installed
    # here at all, because TPM 2.0 emulation does not exist on a Windows host.
    # See docs/DECISIONS.md.
    windows_min_cpus: int = 2
    windows_min_memory_mb: int = 2048
    windows_min_disk_gb: int = 32

    # --- Windows guest-reboot watchdog ---
    # A heuristic workaround for an upstream QEMU/WHPX defect, not a general
    # feature — see kurukuru/reboot_watchdog.py's module docstring for the
    # measurements, the named misfire conditions, and the one-commit removal
    # checklist before touching any of the values below.
    # https://gitlab.com/qemu-project/qemu/-/issues/4410
    windows_reboot_watchdog_enabled: bool = True
    # How often a Windows/Running instance's framebuffer is sampled. Reuses the
    # reconciler's own interval by default (set independently below only if a
    # different cadence is actually needed) rather than adding a second timer
    # nobody asked for.
    windows_reboot_watchdog_interval_seconds: int = 30
    # How long a static, low-colour framebuffer has to persist before it is
    # treated as stuck rather than slow. Every successful boot measured during
    # this project's Windows-guest investigation — dozens of runs, several
    # device-profile variants — reached a graphical stage in under 40 seconds
    # or never reached one at all; there was no slow-but-eventually-fine case
    # in between. 300s is roughly 8x that ceiling: generous on purpose, because
    # a false positive here restarts a healthy VM and destroys unsaved guest
    # state, which is a worse outcome than a human having to notice a hang and
    # restart it themselves.
    windows_reboot_watchdog_stuck_seconds: float = 300.0
    # Distinct RGB colours above which a frame counts as "graphical" rather
    # than SeaBIOS's text-mode boot prompt. Measured: the stuck prompt itself
    # renders as ~2 colours; every graphical stage observed (boot logo, Setup,
    # a desktop) showed 12 or more. See colour_count() in reboot_watchdog.py.
    windows_reboot_watchdog_colour_threshold: int = 8
    # At most one automatic restart per instance in this many seconds. If the
    # guest is stuck again once the cooldown allows another attempt, the
    # instance is marked Error instead of being restarted again — this is a
    # workaround for a hang, not a supervisor that will retry forever.
    windows_reboot_watchdog_cooldown_seconds: float = 3600.0

    #: Directory settings that follow ``state_dir``, and the leaf each takes
    #: under it. Kept as data so adding a directory cannot forget to re-root it.
    _ROOTED_DIRS = {
        "qemu_dir": "qemu",
        "ssh_key_dir": "keys",
        "cloud_init_dir": "cloud-init",
        "iso_dir": "isos",
        "db_backup_dir": "backups",
    }

    #: The database's leaf under ``state_dir``. Separate from ``_ROOTED_DIRS``
    #: because it is a URL rather than a bare path, so it needs its own
    #: spelling on both sides of the comparison.
    _DATABASE_LEAF = DATABASE_LEAF

    #: Same treatment for the CLI's token file: a path, not a directory, so it
    #: needs its own line in the re-rooting below.
    _AUTH_TOKEN_LEAF = "cli-token"

    @model_validator(mode="after")
    def _apply_state_dir(self) -> Settings:
        """Re-root the paths that were left at their defaults.

        Only those. A path someone set explicitly is a decision, and moving it
        because ``state_dir`` also changed would quietly relocate the one path
        they cared enough to name — so an explicit setting always wins, and the
        two can be combined (state elsewhere, ISOs on a big disk) without
        either surprising the other.

        With ``state_dir`` at its default this rewrites every value to exactly
        what it already was, which is what makes the change invisible to
        existing installs.
        """
        root = self.state_dir.rstrip("/\\")
        for field, leaf in self._ROOTED_DIRS.items():
            if getattr(self, field) == f"{DEFAULT_STATE_DIR}/{leaf}":
                object.__setattr__(self, field, f"{root}/{leaf}")
        if self.database_url == f"sqlite:///{DEFAULT_STATE_DIR}/{self._DATABASE_LEAF}":
            object.__setattr__(
                self, "database_url", f"sqlite:///{root}/{self._DATABASE_LEAF}"
            )
        if self.auth_token_file == f"{DEFAULT_STATE_DIR}/{self._AUTH_TOKEN_LEAF}":
            object.__setattr__(
                self, "auth_token_file", f"{root}/{self._AUTH_TOKEN_LEAF}"
            )
        return self

    @property
    def database_path(self) -> Path | None:
        """The file behind ``database_url``, with ``~`` expanded.

        None for anything that is not a SQLite file — an in-memory database, or
        a real server URL if this ever grows one. SQLAlchemy does not expand
        ``~`` (it would open a directory literally named ``~``), so every
        consumer of the URL has to go through here or through
        :attr:`resolved_database_url`.
        """
        prefix = "sqlite:///"
        if not self.database_url.startswith(prefix):
            return None
        raw = self.database_url[len(prefix):]
        if not raw or raw == ":memory:":
            return None
        return Path(raw).expanduser()

    @property
    def resolved_database_url(self) -> str:
        """``database_url`` with ``~`` expanded — what actually opens the file.

        A relative path is left relative. Anyone who sets
        ``KURUKURU_DATABASE_URL=sqlite:///./kurukuru.db`` has asked for the
        CWD-relative behaviour explicitly, and honouring that is the difference
        between a default that was wrong and a setting that is not overridable.
        """
        path = self.database_path
        return f"sqlite:///{path.as_posix()}" if path is not None else self.database_url

    @property
    def default_database_path(self) -> Path | None:
        """Where the database lands when ``database_url`` was left alone.

        Used to tell "this install is on the default layout" from "someone
        named a path", which is what gates the one-time relocation in
        ``kurukuru.database``. Comparing against this rather than against a flag
        keeps the rule the same one ``_apply_state_dir`` uses: explicit wins.
        """
        root = self.state_dir.rstrip("/\\")
        return Path(f"{root}/{self._DATABASE_LEAF}").expanduser()


@lru_cache
def get_settings() -> Settings:
    """Cached settings accessor — safe to use as a FastAPI dependency.

    The legacy-prefix shim runs here rather than at import time so that it runs
    exactly once, on the same cache boundary as the settings it feeds, and so a
    test that manipulates the environment and clears this cache gets the shim
    applied to what it just set.
    """
    for old, new in apply_legacy_env():
        logger.warning(
            "%s is deprecated and will stop being read in a future release. "
            "Rename it to %s.", old, new,
        )
    return Settings()
