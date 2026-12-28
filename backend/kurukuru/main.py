"""
Kurukuru — API entrypoint.

Run (dev):
    uvicorn kurukuru.main:app --reload --port 8000
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse

from kurukuru.security import guard as security_guard
from sqlmodel import Session

from kurukuru.caller import CallerMiddleware
from kurukuru.config import CONFIG_FILE, Settings, get_settings
from kurukuru.database import get_session, init_db
from kurukuru.engines import EngineRegistry, get_engine_registry
from kurukuru.dashboard import mount_dashboard
from kurukuru.security_headers import SecurityHeadersMiddleware
from kurukuru.state_permissions import owner_only_umask
from kurukuru.product import API_PREFIX, CLI_NAME
from kurukuru.reboot_watchdog import host_can_hang

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger("kurukuru")

settings = get_settings()


def _reconcile_once() -> None:
    """One full reconciliation pass, in its own DB session (blocking)."""
    from sqlmodel import Session

    from kurukuru.database import engine as db_engine
    from kurukuru.engines import get_engine_registry
    from kurukuru.routers.instances import reconcile_all

    with Session(db_engine) as session:
        reconcile_all(session, get_engine_registry())


#: How soon after startup the first reconcile runs.
_FIRST_RECONCILE_SECONDS = 2


async def _reconcile_loop(interval: int) -> None:
    """Periodically fold hypervisor state back into the database.

    Without this the DB only ever learns the truth twice: once after launch and
    whenever a human presses Refresh. Anything missed in that first sample — an
    IP not yet published, a hypervisor that was briefly unreachable — stuck
    permanently, and out-of-band changes (a VM stopped from the CLI) never
    showed up at all.

    The first pass comes seconds after startup, not a whole interval later: a
    host reboot or a logout stops every VM while the backend is down, and until
    a pass runs each one is still listed as Running (DECISIONS #82). It still
    sleeps briefly first so startup stays fast, runs the blocking pass in a worker
    thread so the event loop keeps serving, and never lets an exception kill the
    loop — an engine being down must not end reconciliation for everything else.
    """
    delay = min(interval, _FIRST_RECONCILE_SECONDS)
    while True:
        await asyncio.sleep(delay)
        delay = interval
        try:
            await asyncio.to_thread(_reconcile_once)
        except Exception:  # noqa: BLE001 - the loop must outlive any single pass
            logger.exception("Background reconciliation pass failed")


def _reboot_watchdog_once() -> None:
    """One watchdog pass, in its own DB session (blocking).

    A heuristic workaround for an upstream QEMU/WHPX defect, not a general
    health check — see kurukuru/reboot_watchdog.py's module docstring before
    touching this. https://gitlab.com/qemu-project/qemu/-/issues/4410
    """
    from sqlmodel import Session

    from kurukuru.database import engine as db_engine
    from kurukuru.routers.instances import windows_reboot_watchdog_pass

    with Session(db_engine) as session:
        windows_reboot_watchdog_pass(session, get_settings())


async def _reboot_watchdog_loop(interval: int) -> None:
    """Periodically check every running Windows guest for the stuck-reboot
    symptom this workaround exists for. Same shape as ``_reconcile_loop`` and
    for the same reasons: sleep first, run blocking work off the event loop,
    never let one bad pass end the loop.
    """
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(_reboot_watchdog_once)
        except Exception:  # noqa: BLE001 - the loop must outlive any single pass
            logger.exception("Windows reboot-watchdog pass failed")


def _warn_if_no_account() -> None:
    """Say what to run when the install has no owner yet.

    Without this the symptom is every request answering 401 and nothing
    explaining why — which is exactly what an upgrade to this version looks
    like from the outside. The instruction is logged at WARNING so it survives
    a quiet log level, and names the command rather than describing it.
    """
    from sqlmodel import Session, select

    from kurukuru.database import engine
    from kurukuru.models import User

    try:
        with Session(engine) as session:
            if session.exec(select(User)).first() is not None:
                return
    except Exception as exc:  # pragma: no cover - a broken DB is reported elsewhere
        logger.debug("Could not check for accounts: %s", exc)
        return

    logger.warning(
        "No account exists yet, so every request except /health and the login "
        "routes will answer 401. Create the owner account on this machine with: "
        "kurukuru auth init"
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Startup/shutdown hooks, with everything written in between owner-only."""
    with owner_only_umask():
        async with _lifespan(app):
            yield


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Read fresh, not the module-level `settings` above — that one is bound
    # once at import time, and every test's `isolated_state` fixture patches
    # the *function* `get_settings` (discovered on already-imported modules,
    # including this one), not a value some module already cached from
    # calling it before the patch existed. In production `get_settings()` is
    # lru_cache'd, so this returns the identical object the module-level name
    # does — no behaviour change there. In tests, this is what actually picks
    # up the patched, tmp_path-rooted settings: real state directory
    # (DECISIONS #59), so it matters.
    settings = get_settings()

    # The resolved URL, not the configured one: "~/.kurukuru/kurukuru.db" and the
    # absolute path it expands to are the same setting, but only one of them is
    # a path you can go and look at.
    logger.info("Initializing database (%s)...", settings.resolved_database_url)
    init_db()

    # Seed the image catalog so it is never empty and every instance can record
    # which image it came from, including ones launched without choosing.
    from kurukuru.routers.images import ensure_builtin_image

    try:
        ensure_builtin_image(settings)
    except Exception:  # noqa: BLE001 - a catalog hiccup must not block startup
        logger.exception("Could not register the built-in image")

    # A project to file everything under. The migration seeds it too, but a
    # database built by create_all alone never runs the migration.
    from kurukuru.routers.projects import ensure_default_project

    try:
        ensure_default_project()
    except Exception:  # noqa: BLE001 - same reasoning as the image catalog
        logger.exception("Could not create the default project")

    # The network every instance is on. Same reasoning as the default project.
    from kurukuru.routers.networks import ensure_default_network

    try:
        ensure_default_network()
    except Exception:  # noqa: BLE001 - same reasoning as the image catalog
        logger.exception("Could not create the default network")

    # Adopt (never regenerate) the orchestrator's own keypair as a catalog row,
    # so it is selectable in the UI and stays the default for new launches.
    from kurukuru.routers.keypairs import ensure_orchestrator_keypair

    try:
        ensure_orchestrator_keypair(settings)
    except Exception:  # noqa: BLE001 - same reasoning as the image catalog
        logger.exception("Could not register the orchestrator keypair")

    # Trim the event log once, here. The table only grows, and a local install
    # that has been up for a year would otherwise carry every event it ever
    # recorded. See app/events.py for why this is by age alone.
    from kurukuru.events import prune_events

    prune_events(settings.event_retention_days)

    from kurukuru.event_feed import close_feed_when_server_stops

    feed_closer = asyncio.create_task(close_feed_when_server_stops())

    reconciler: asyncio.Task[None] | None = None
    if settings.reconcile_interval_seconds > 0:
        reconciler = asyncio.create_task(
            _reconcile_loop(settings.reconcile_interval_seconds)
        )
        logger.info(
            "Background reconciler every %ss", settings.reconcile_interval_seconds
        )

    reboot_watchdog: asyncio.Task[None] | None = None
    if settings.windows_reboot_watchdog_enabled and host_can_hang():
        reboot_watchdog = asyncio.create_task(
            _reboot_watchdog_loop(settings.windows_reboot_watchdog_interval_seconds)
        )
        logger.info(
            "Windows reboot watchdog every %ss (workaround for an upstream "
            "QEMU/WHPX defect — see docs/WINDOWS.md)",
            settings.windows_reboot_watchdog_interval_seconds,
        )

    _warn_if_no_account()
    logger.info("%s v%s ready.", settings.app_name, settings.app_version)
    yield

    feed_closer.cancel()
    with suppress(asyncio.CancelledError):
        await feed_closer
    if reconciler is not None:
        reconciler.cancel()
        with suppress(asyncio.CancelledError):
            await reconciler
    if reboot_watchdog is not None:
        reboot_watchdog.cancel()
        with suppress(asyncio.CancelledError):
            await reboot_watchdog
    logger.info("Shutting down.")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    lifespan=lifespan,
    # Closed by default. Registered here rather than per router so a route added
    # later is protected the moment it exists, and making one public is a
    # deliberate edit to kurukuru.security.PUBLIC_ROUTES that a reviewer will see.
    dependencies=[Depends(security_guard)],
    # FastAPI's generated documentation routes are registered directly on the
    # router and do NOT receive the application dependencies above — measured:
    # the route-coverage test found /docs, /redoc, /openapi.json and
    # /docs/oauth2-redirect answering 200 to an anonymous caller. They are
    # turned off here and re-served below, as ordinary routes, so the guard
    # applies to them like everything else.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


#: The system endpoints. A router rather than decorators on ``app`` so that
#: they mount under ``API_PREFIX`` alongside every other route — ``/settings``
#: in particular is one of the eight paths the dashboard also wants.
system = APIRouter(tags=["system"])


@system.get("/openapi.json", include_in_schema=False)
def openapi_schema() -> dict:
    return app.openapi()


@system.get("/docs", include_in_schema=False)
def swagger_ui() -> HTMLResponse:
    return get_swagger_ui_html(
        openapi_url=f"{API_PREFIX}/openapi.json", title=f"{settings.app_name} API"
    )


@system.get("/redoc", include_in_schema=False)
def redoc_ui() -> HTMLResponse:
    return get_redoc_html(
        openapi_url=f"{API_PREFIX}/openapi.json", title=f"{settings.app_name} API"
    )

# Empty by default, because the dashboard is served from this origin and there
# is nothing cross-origin left to permit. `allow_credentials=True` is what makes
# every entry here expensive: it permits the session cookie to travel, so each
# origin listed is a page allowed to act as the signed-in user. There is no
# regex form (DECISIONS #45).
#
# The middleware is registered unconditionally even when the list is empty. A
# CORS middleware with no allowed origins does not *permit* anything; it answers
# preflights with a refusal, which is a clearer failure for a misconfigured dev
# setup than no CORS handling at all.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@system.get("/health", tags=["system"])
def health(
    registry: EngineRegistry = Depends(get_engine_registry),
) -> dict[str, object]:
    """Liveness, plus whether the hypervisor underneath is actually usable.

    A control plane that answers "ok" while its engine is broken sends people
    debugging the wrong layer, so the engine's own view is reported here — one
    glance instead of a session with the logs.
    """
    payload: dict[str, object] = {
        "status": "ok",
        "service": settings.app_name,
        # Reported here because /health is the one route reachable without a
        # credential, so it is what a supervisor, an upgrade check or a bug
        # report can actually read. One definition, in kurukuru.product.
        "version": settings.app_version,
    }
    try:
        qemu = registry.get("qemu")
        engine_info = qemu.describe()
        support = engine_info.get("support")
        payload["engine"] = {
            "name": engine_info.get("name"),
            "available": engine_info.get("available"),
            "version": _qemu_version(),
            "accel": engine_info.get("acceleration"),
            "accel_available": engine_info.get("accelerated"),
            "base_image_present": engine_info.get("base_image_present"),
            # Version *and* capabilities. The version alone cannot say whether
            # this build can give a guest a TPM or boot UEFI under the
            # accelerator in use, and those are the answers people need.
            "support": support,
        }
        if not engine_info.get("available"):
            payload["status"] = "degraded"
        # An out-of-range or capability-limited build is worth saying out loud,
        # but it is not degradation: everything this backend does today still
        # works. Surfaced as its own field so the dashboard can warn without
        # the health badge crying wolf.
        if isinstance(support, dict) and support.get("warnings"):
            payload["warnings"] = support["warnings"]
    except Exception as exc:  # noqa: BLE001 - liveness must answer regardless
        logger.warning("Health: engine probe failed: %s", exc)
        payload["status"] = "degraded"
        payload["engine"] = {"available": False, "error": str(exc)}
    return payload


def _qemu_version() -> str | None:
    """First line of ``qemu-system-x86_64 --version``, or None if unreadable."""
    import subprocess

    try:
        proc = subprocess.run(
            [settings.qemu_system_binary, "--version"],
            capture_output=True, text=True, timeout=settings.cli_timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return (proc.stdout or "").splitlines()[0].strip() or None if proc.returncode == 0 else None


@system.get("/diagnostics", tags=["system"])
def diagnostics(
    session: Session = Depends(get_session),
    request_settings: Settings = Depends(get_settings),
    registry: EngineRegistry = Depends(get_engine_registry),
) -> dict[str, object]:
    """Host-side facts a client cannot see for itself.

    This exists for ``kurukuru doctor``. Everything it reports is a property of the
    machine the *backend* runs on — whether the instance store is writable, how
    much room is left on that volume, whether the orchestrator's keypair exists
    — and a client that guessed at them by looking at its own filesystem would
    be answering about the wrong host the moment the two are not the same.

    Facts only, deliberately: no pass/fail verdicts and no remedies. What counts
    as healthy is a judgement for the caller, and baking the CLI's opinion into
    an HTTP endpoint would make every other client inherit it.

    **Scope is deliberately the minimum ``doctor`` reads.** There is no
    authentication anywhere in this API, so everything here is readable by
    anything that can reach the port. No key contents (the private key is never
    read at all, and the public half belongs to ``GET /ssh-key``, which exists
    for callers who actually want it), no configuration dump, and no path that
    is not already reported by ``/engines`` or ``/ssh-key`` — each of the three
    paths below is one ``doctor`` prints, because a remedy that cannot say
    *where* it looked is not a remedy.
    """
    import platform
    import shutil

    payload: dict[str, object] = {
        "api": {"version": settings.app_version},
        "python": platform.python_version(),
    }

    try:
        engine_info = registry.get("qemu").describe()
        payload["engine"] = {
            "available": engine_info.get("available"),
            "version": _qemu_version(),
            "accel": engine_info.get("acceleration"),
            "accel_available": engine_info.get("accelerated"),
            "base_image": engine_info.get("base_image"),
            "base_image_present": engine_info.get("base_image_present"),
            # Facts, per this endpoint's contract: which build, whether it sits
            # in the tested range, and what it can do. `doctor` decides what to
            # call healthy — the verdict is not baked in here.
            "support": engine_info.get("support"),
        }
    except Exception as exc:  # noqa: BLE001 - diagnostics must answer regardless
        logger.warning("Diagnostics: engine probe failed: %s", exc)
        payload["engine"] = {"available": False, "error": str(exc)}

    # The instance store. Reported for the *deepest existing* ancestor when the
    # directory has not been created yet, because on a fresh install the answer
    # the user needs is about the volume it will live on.
    store = Path(request_settings.qemu_dir).expanduser() / "instances"
    probe = store
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    store_info: dict[str, object] = {
        "path": str(store),
        "exists": store.exists(),
        "writable": os.access(probe, os.W_OK),
        "free_bytes": None,
    }
    try:
        store_info["free_bytes"] = shutil.disk_usage(probe).free
    except OSError as exc:
        store_info["error"] = str(exc)
    payload["instance_store"] = store_info

    # Whether a keypair exists and where — not what is in it. get_public_key is
    # what forces generation on first access, which is the right behaviour for a
    # diagnostic ("run doctor" should leave you with a keypair, not a lecture
    # about not having one), so it is called and its result discarded.
    from kurukuru.ssh_keys import SSHKeyError, get_private_key_path, get_public_key

    try:
        get_public_key(request_settings)
        payload["ssh_key"] = {
            "present": True,
            "private_key_path": str(get_private_key_path(request_settings)),
            "error": None,
        }
    except SSHKeyError as exc:
        payload["ssh_key"] = {"present": False, "private_key_path": None, "error": str(exc)}

    # Windows' own application-control state. A fact, like everything else
    # here: it is the difference between "the engine is unavailable" and "the
    # engine is fine and Windows will not let it run", and nothing else in the
    # product can tell those apart. `doctor` supplies the verdict.
    from kurukuru.win_security import smart_app_control_state

    payload["smart_app_control"] = smart_app_control_state().as_dict()

    # Whether the QEMU binaries in use are the ones this build would have
    # picked for itself. Reported because an override silently replaces the
    # bundled-QEMU resolution, and the 0.1.0 release note told people to set
    # exactly these two variables — so on an upgraded install they now override
    # a resolution that is already correct, and on an all-users install (which
    # 0.1.2 no longer offers) they point at a path that does not exist.
    #
    # Compared against the resolved default rather than read from os.environ:
    # a value set in a .env file overrides just as completely and would not
    # show up in the environment at all.
    from kurukuru.config import bundled_qemu_binary

    overrides: dict[str, dict[str, object]] = {}
    for field, leaf, env in (
        ("qemu_system_binary", "qemu-system-x86_64", "KURUKURU_QEMU_SYSTEM_BINARY"),
        ("qemu_img_binary", "qemu-img", "KURUKURU_QEMU_IMG_BINARY"),
    ):
        in_use = getattr(request_settings, field)
        default = bundled_qemu_binary(leaf) or leaf
        if in_use != default:
            overrides[env] = {
                "in_use": in_use,
                "would_be": default,
                # Resolved the way the engine resolves it: an override may
                # legitimately be a bare name found on PATH, and reporting
                # that as missing would send someone to fix the wrong thing.
                "exists": bool(
                    shutil.which(in_use) or Path(in_use).expanduser().is_file()
                ),
            }
    payload["qemu_overrides"] = overrides

    # Which host this is, so `doctor` gives advice for it — the backend's host,
    # not the CLI's, since the remedy is for wherever the backend runs. On
    # Linux, the facts that decide whether VMs can start there at all
    # (kurukuru.linux_host) and which state tree is in use, because on Linux
    # that is a policy with two answers (DECISIONS #69).
    import sys

    from kurukuru.config import install_kind

    host: dict[str, object] = {"platform": sys.platform, "install": install_kind()}
    if sys.platform.startswith("linux"):
        from kurukuru import linux_host
        from kurukuru.product import STATE_DIR, xdg_state_dir

        host["linux"] = linux_host.describe().as_dict()
        in_use = Path(request_settings.state_dir).expanduser()
        dotfile = Path(STATE_DIR).expanduser()
        xdg = Path(xdg_state_dir()).expanduser()
        host["state"] = {
            "path": str(in_use),
            "dotfile_tree_in_use": in_use == dotfile,
            "dotfile_tree_exists": dotfile.exists(),
            "xdg_path": str(xdg),
            "xdg_tree_exists": xdg.exists(),
        }
    payload["host"] = host

    from kurukuru.host_capacity import memory_in_use

    payload["memory"] = memory_in_use(session)

    return payload


@system.get("/settings", tags=["system"])
def effective_settings(
    request_settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    """The configuration this backend is actually running with.

    Read-only, and every entry carries the environment variable that controls
    it. That pairing is the point: a settings screen that shows a value without
    saying how to change it has told the user only half of what they came for.

    Nothing here is editable at runtime, and that is a real constraint rather
    than unfinished work. Settings are read once and cached (``get_settings``
    is ``lru_cache``d), several are consumed at startup, and the ones naming
    directories are load-bearing for VMs already on disk — moving
    ``KURUKURU_QEMU_DIR`` under a running instance would strand its disk. Restart
    the backend after changing any of them.

    Separate from ``/diagnostics`` deliberately. That endpoint is scoped to the
    facts ``doctor`` needs and explicitly carries no configuration dump; this
    one is the configuration dump. Merging them would put the whole config
    behind an endpoint documented as the minimum.
    """
    from kurukuru.engines.images import base_image_path

    def entry(
        key: str, label: str, value: object, env: str, kind: str = "text"
    ) -> dict[str, object]:
        """One setting. ``kind`` is a presentation hint, not a type.

        Only "path" exists, and only because a client cannot tell one from a
        string by looking: a path wants to be monospaced, truncated from the
        end and copyable, and the dashboard renders every path that way. The
        alternative was for the UI to guess from the group's display name,
        which would have made a heading into an API contract.
        """
        return {"key": key, "label": label, "value": value, "env": env, "kind": kind}

    def path_entry(key: str, label: str, value: object, env: str) -> dict[str, object]:
        return entry(key, label, value, env, kind="path")

    s = request_settings
    return {
        # How to change any of this, answered for the build the user is
        # actually running. The dashboard used to say "put it in backend/.env
        # and restart the backend" unconditionally — two instructions, neither
        # of which names anything that exists on an installed machine: there is
        # no backend/ directory, and no terminal holding a process to restart.
        #
        # Sent from here rather than decided in the dashboard because only the
        # backend knows whether it is frozen, and because the file path is the
        # backend's own fact.
        "configuration": {
            "installed": bool(getattr(sys, "frozen", False)),
            "config_file": str(CONFIG_FILE),
            "restart_command": f"{CLI_NAME} restart",
        },
        "groups": [
            {
                "name": "Paths",
                "description": (
                    "Where this backend keeps its state. Every directory below "
                    "defaults to a subdirectory of the state directory."
                ),
                "settings": [
                    path_entry("state_dir", "State directory", s.state_dir, "KURUKURU_STATE_DIR"),
                    # The resolved file, not the URL. This is the one path a
                    # user is most likely to go looking for — it used to be
                    # wherever the backend happened to be started from — so it
                    # is shown as somewhere you can actually navigate to.
                    path_entry(
                        "database", "Database",
                        str(s.database_path or s.database_url), "KURUKURU_DATABASE_URL",
                    ),
                    path_entry("qemu_dir", "Instance store", s.qemu_dir, "KURUKURU_QEMU_DIR"),
                    path_entry("iso_dir", "ISO directory", s.iso_dir, "KURUKURU_ISO_DIR"),
                    path_entry(
                        "ssh_key_dir", "Key directory", s.ssh_key_dir, "KURUKURU_SSH_KEY_DIR"
                    ),
                    path_entry(
                        "cloud_init_dir", "Cloud-init directory",
                        s.cloud_init_dir, "KURUKURU_CLOUD_INIT_DIR",
                    ),
                ],
            },
            {
                "name": "Capacity",
                "description": (
                    "How much of the host instances may be given. Held back "
                    "memory protects the host from being driven into swap."
                ),
                "settings": [
                    entry(
                        "host_reserve_memory_mb", "Host memory reserve (MB)",
                        s.host_reserve_memory_bytes // (1024**2),
                        "KURUKURU_HOST_RESERVE_MEMORY_BYTES",
                    ),
                    entry(
                        "cpu_oversubscribe_factor", "vCPU oversubscribe factor",
                        s.cpu_oversubscribe_factor, "KURUKURU_CPU_OVERSUBSCRIBE_FACTOR",
                    ),
                    entry(
                        "min_instance_memory_mb", "Minimum instance memory (MB)",
                        s.min_instance_memory_mb, "KURUKURU_MIN_INSTANCE_MEMORY_MB",
                    ),
                    entry(
                        "min_instance_disk_gb", "Minimum instance disk (GB)",
                        s.min_instance_disk_gb, "KURUKURU_MIN_INSTANCE_DISK_GB",
                    ),
                    # Windows will not install below these, so they are shown
                    # beside the Linux floors rather than hidden — a user
                    # wondering why a 1 GB Windows launch was refused should be
                    # able to find the number that refused it.
                    entry(
                        "windows_min_memory_mb", "Minimum Windows memory (MB)",
                        s.windows_min_memory_mb, "KURUKURU_WINDOWS_MIN_MEMORY_MB",
                    ),
                    entry(
                        "windows_min_disk_gb", "Minimum Windows disk (GB)",
                        s.windows_min_disk_gb, "KURUKURU_WINDOWS_MIN_DISK_GB",
                    ),
                ],
            },
            {
                "name": "QEMU",
                "description": "The hypervisor and the image every instance starts from.",
                "settings": [
                    entry(
                        "qemu_system_binary", "System binary",
                        s.qemu_system_binary, "KURUKURU_QEMU_SYSTEM_BINARY",
                    ),
                    entry("qemu_img_binary", "Image tool", s.qemu_img_binary, "KURUKURU_QEMU_IMG_BINARY"),
                    entry(
                        "qemu_cpu_model", "Guest CPU model",
                        s.qemu_cpu_model or "(derived from the accelerator and guest OS)",
                        "KURUKURU_QEMU_CPU_MODEL",
                    ),
                    entry(
                        "qemu_version_min", "Minimum QEMU version",
                        s.qemu_version_min, "KURUKURU_QEMU_VERSION_MIN",
                    ),
                    entry(
                        "qemu_version_max_tested", "Highest tested QEMU version",
                        s.qemu_version_max_tested, "KURUKURU_QEMU_VERSION_MAX_TESTED",
                    ),
                    path_entry(
                        "base_image", "Base image",
                        str(base_image_path(s)), "KURUKURU_QEMU_BASE_IMAGE_NAME",
                    ),
                ],
            },
            {
                "name": "Timing",
                "description": "How long the backend waits for guests and hypervisor calls.",
                "settings": [
                    entry(
                        "qemu_boot_timeout_seconds", "Boot timeout (s)",
                        s.qemu_boot_timeout_seconds, "KURUKURU_QEMU_BOOT_TIMEOUT_SECONDS",
                    ),
                    entry(
                        "qemu_shutdown_timeout_seconds", "Shutdown grace (s)",
                        s.qemu_shutdown_timeout_seconds, "KURUKURU_QEMU_SHUTDOWN_TIMEOUT_SECONDS",
                    ),
                    entry(
                        "reconcile_interval_seconds", "Reconcile interval (s)",
                        s.reconcile_interval_seconds, "KURUKURU_RECONCILE_INTERVAL_SECONDS",
                    ),
                    entry(
                        "degraded_after_seconds", "Degraded after (s)",
                        s.degraded_after_seconds, "KURUKURU_DEGRADED_AFTER_SECONDS",
                    ),
                    entry(
                        "event_retention_days", "Event retention (days)",
                        s.event_retention_days, "KURUKURU_EVENT_RETENTION_DAYS",
                    ),
                ],
            },
            {
                "name": "Guests",
                "description": "Defaults baked into every instance at launch.",
                "settings": [
                    entry("default_vm_user", "Default user", s.default_vm_user, "KURUKURU_DEFAULT_VM_USER"),
                    entry(
                        "qemu_guest_nameservers", "Guest nameservers",
                        ", ".join(s.qemu_guest_nameservers) or "(DHCP/SLIRP default)",
                        "KURUKURU_QEMU_GUEST_NAMESERVERS",
                    ),
                    entry(
                        "ssh_port_range", "SSH port pool",
                        f"{s.qemu_ssh_port_min}-{s.qemu_ssh_port_max}",
                        "KURUKURU_QEMU_SSH_PORT_MIN / _MAX",
                    ),
                    entry(
                        "vnc_port_range", "VNC port pool",
                        f"{s.qemu_vnc_port_min}-{s.qemu_vnc_port_max}",
                        "KURUKURU_QEMU_VNC_PORT_MIN / _MAX",
                    ),
                ],
            },
        ],
    }


@system.get("/engines", tags=["system"])
def list_engines(
    registry: EngineRegistry = Depends(get_engine_registry),
) -> list[dict[str, object]]:
    """Expose the compute-engine catalog and each driver's live status.

    The dashboard's engine selector reads this instead of hardcoding names, and
    it is where QEMU reports whether it got hardware acceleration (WHPX) or fell
    back to TCG software emulation.
    """
    catalog: list[dict[str, object]] = []
    for name in registry.names():
        try:
            catalog.append(registry.get(name).describe())
        except Exception as exc:  # noqa: BLE001 - a broken driver must not 500 the page
            logger.warning("Engine '%s' failed to describe itself: %s", name, exc)
            catalog.append({"name": name, "available": False, "error": str(exc)})
    return catalog


@system.get("/host/capacity", tags=["system"])
def host_capacity(
    session: Session = Depends(get_session),
    request_settings: Settings = Depends(get_settings),
    registry: EngineRegistry = Depends(get_engine_registry),
) -> dict[str, object]:
    """What this host can still give a new instance.

    Reports totals, what is already committed, and what remains allocatable —
    the launch form needs all three to explain a limit rather than just enforce
    one. Cached briefly so dashboard polling doesn't re-probe psutil.
    """
    from kurukuru.host_capacity import get_capacity

    capacity = get_capacity(session, request_settings)
    payload = capacity.as_dict()

    # The accelerator probe belongs to the engine, not to psutil.
    try:
        qemu = registry.get("qemu")
        payload["accel"] = qemu.accel()  # type: ignore[attr-defined]
        # Hardware-backed, whichever platform's accelerator that is — asking
        # "== whpx" here reported every KVM host as unaccelerated.
        from kurukuru.engines.qemu import HARDWARE_ACCELS

        payload["accel_available"] = payload["accel"] in HARDWARE_ACCELS
    except Exception as exc:  # noqa: BLE001 - capacity must survive a broken engine
        logger.warning("Could not probe the accelerator: %s", exc)
        payload["accel"], payload["accel_available"] = None, False

    return payload


@system.get("/isos", tags=["system"])
def list_boot_isos(
    request_settings: Settings = Depends(get_settings),
) -> list[dict[str, object]]:
    """Boot media available in the configured ISO directory.

    Files are placed there by hand; this is a read-only listing so the launch
    modal can offer real choices instead of a free-text filename field.
    """
    from kurukuru.isos import list_isos

    return [
        {
            "name": iso.name,
            "size_bytes": iso.size_bytes,
            "modified_at": iso.modified_at.isoformat(),
        }
        for iso in list_isos(request_settings)
    ]


@system.get("/flavors", tags=["system"])
def list_flavors(
    request_settings: Settings = Depends(get_settings),
) -> dict[str, dict[str, int]]:
    """Sizing presets — starting points the launch form can fill in.

    These are defaults, not limits: a user may edit the numbers afterwards, and
    the real bound is host capacity.

    Numbers only, deliberately. This used to return each size twice — once as
    an integer and once pre-formatted for display — which was two spellings of
    one fact with nothing enforcing they agreed. Presentation belongs to the
    client, which already formats sizes elsewhere.

    Takes the dependency rather than reading the module-level ``settings``,
    which is what it did — the same defect DECISIONS #59 fixed in ``/ssh-key``,
    surviving one route further down the same file. A route that reads an
    import-time snapshot answers from the configuration the process started
    with, so a test that redirects settings, or any future reload, is ignored
    silently and the answer merely looks plausible.
    """
    return {
        name: {"cpus": spec.cpus, "memory_mb": spec.memory_mb, "disk_gb": spec.disk_gb}
        for name, spec in request_settings.flavors.items()
    }


@system.get("/ssh-key", tags=["system"])
def ssh_key(request_settings: Settings = Depends(get_settings)) -> dict[str, str]:
    """Return the orchestrator's public key so the UI/user can inspect it.

    The keypair is generated on first access. ``private_key_path`` is what the
    dashboard puts behind ``ssh -i`` — VMs only ever trust the orchestrator's
    key, so a command without it fails with "Permission denied (publickey)"
    unless the user happens to have that key loaded in an agent. Only the
    *public* key contents are returned.
    """
    from kurukuru.ssh_keys import SSHKeyError, get_private_key_path, get_public_key

    try:
        private_key_path = str(get_private_key_path(request_settings))
        return {
            "public_key": get_public_key(request_settings),
            "private_key_path": private_key_path,
            # Retained under its original name for pre-existing consumers.
            "key_path": private_key_path,
            # The login *new* instances will get. Deliberately still the
            # setting: this endpoint describes the orchestrator's key, not any
            # one VM, so it has no row to read. Per-instance logins live on the
            # instance — see Instance.ssh_user, which is what "Copy SSH" uses.
            "ssh_user": request_settings.default_vm_user,
        }
    except SSHKeyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


from kurukuru.routers import (  # noqa: E402
    apps, auth as auth_routes,
    events, images, instances, keypairs, networks, projects, snapshots, user_data,
    volume_snapshots, volumes,
)

# Everything the API serves is collected under one router and mounted once, so
# there is a single place that decides where the API lives. Nothing is attached
# to ``app`` directly any more: a route registered outside this block would sit
# at the root, where the dashboard's own paths are, and shadow a page.
api = APIRouter(prefix=API_PREFIX)
api.include_router(system)
api.include_router(auth_routes.router)
api.include_router(projects.router)
api.include_router(instances.router)
api.include_router(images.router)
api.include_router(keypairs.router)
api.include_router(snapshots.router)
api.include_router(events.router)
api.include_router(volumes.router)
api.include_router(volume_snapshots.router)
api.include_router(networks.router)
api.include_router(user_data.router)
api.include_router(apps.router)
app.include_router(api)

# Last, and the order is what makes it safe: the dashboard's catch-all only ever
# sees a path no API route claimed.
_dashboard_root = mount_dashboard(app, settings.dashboard_dir or None)


# --------------------------------------------------------------------------- #
# The browser is the threat model, not the network
# --------------------------------------------------------------------------- #
# Binding loopback keeps other machines out. It does not keep *pages* out: a
# browser will happily send a request to 127.0.0.1 from any site the user has
# open, with the session cookie attached. These two middlewares address that,
# and are registered here — after the routes, before startup — because the CSP
# is built from the index.html actually being served.
#
# Registration order is reversed at runtime: the last one added is the outermost,
# so TrustedHost goes last and rejects a rebound Host before anything else runs.
app.add_middleware(SecurityHeadersMiddleware, dashboard_root=_dashboard_root)

# Any position outside the router works; see kurukuru/caller.py.
app.add_middleware(CallerMiddleware)

# DNS rebinding is the attack this closes. An attacker's domain is made to
# resolve to 127.0.0.1, so their page becomes *same-origin* with this server —
# at which point the CSRF token stops helping, because their script can simply
# read it. The Host header is the one thing that still names where the browser
# thought it was going, and a rebound request carries the attacker's name in it.
#
# Derived from the bind address rather than hard-coded, because binding a LAN
# address is supported (loudly, with a warning) and hard-coding loopback here
# would break it in a way that looks like a networking fault.
_allowed_hosts = sorted(
    {settings.host, "localhost", "127.0.0.1", "::1", "[::1]"} - {"", "0.0.0.0", "::"}
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=_allowed_hosts)
