"""
Ready-made apps: a VM that arrives with something already set up in it.

An app is a cloud-config of ours, merged between the login and the user's own
user-data. It runs one script on first boot. The guest then says how that went
by writing a line to its serial console, which QEMU already copies to a file on
the host, so there is no port to open and nothing in the guest that can call us.

What the guest writes there is only ever shown as a status. A guest can lie in
it, about itself, and gains nothing.

Scripts install from Ubuntu's own archive, whose packages apt verifies. Adding
an app that downloads anything else needs a pinned checksum.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any


class AppState(str, Enum):
    INSTALLING = "installing"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class AppPort:
    guest: int
    description: str


@dataclass(frozen=True)
class App:
    id: str
    name: str
    summary: str
    #: Used when a launch gives no size, and the least it is allowed to give.
    cpus: int
    memory_mb: int
    disk_gb: int
    #: Shell, run once as root under ``set -eu``. ``$APP_USER`` is the login.
    script: str
    #: ``(label, text)``. ``{cli}`` is our command, ``{name}`` the instance and
    #: ``{port_N}`` the host port that reaches guest port N.
    steps: tuple[tuple[str, str], ...]
    ports: tuple[AppPort, ...] = ()


_APT = (
    "export DEBIAN_FRONTEND=noninteractive\n"
    "apt() { apt-get -q -o DPkg::Lock::Timeout=300 -o Acquire::Retries=3 \"$@\"; }\n"
    "apt update\n"
)

APPS: tuple[App, ...] = (
    App(
        id="docker",
        name="Docker",
        summary="Docker Engine and Compose, ready for your containers.",
        cpus=2,
        memory_mb=2048,
        disk_gb=20,
        script=_APT + (
            "apt install -y docker.io docker-compose-v2\n"
            'usermod -aG docker "$APP_USER"\n'
            "systemctl enable --now docker\n"
            "docker info > /dev/null\n"
        ),
        steps=(
            ("Run a container", "{cli} ssh {name} -- docker run --rm hello-world"),
            ("Copy a project in", "{cli} cp -r ./my-app {name}:my-app"),
            ("Open a container's port", "{cli} net forward {name} 8080 80"),
        ),
    ),
    App(
        id="postgresql",
        name="PostgreSQL",
        summary="A PostgreSQL database that programs on this computer can connect to.",
        cpus=1,
        memory_mb=1024,
        disk_gb=10,
        ports=(AppPort(5432, "PostgreSQL"),),
        # The password is made in the guest and never leaves it unasked, so it
        # is not in our database, its backups, or a viewer's reach. Only the
        # gateway may connect: that is this computer, through the port forward.
        script=_APT + r"""apt install -y postgresql
conf=$(ls -d /etc/postgresql/*/main | sort -V | tail -n 1)
echo "listen_addresses = '*'" > "$conf/conf.d/kurukuru.conf"
grep -q kurukuru "$conf/pg_hba.conf" ||
  echo 'host all all 10.0.2.2/32 scram-sha-256 # kurukuru' >> "$conf/pg_hba.conf"
systemctl enable postgresql
systemctl restart postgresql
home=$(getent passwd "$APP_USER" | cut -d: -f6)
file="$home/postgresql-password"
[ -s "$file" ] || (umask 077; od -An -N16 -tx1 /dev/urandom | tr -d ' \n' > "$file")
chown "$APP_USER:" "$file"
sql() { runuser -u postgres -- psql -v ON_ERROR_STOP=1 -qtA "$@"; }
tries=0
until sql -c 'select 1' > /dev/null 2>&1; do
  tries=$((tries + 1)); [ "$tries" -lt 60 ]; sleep 1
done
[ "$(sql -c "select 1 from pg_roles where rolname = 'app'")" = 1 ] || sql -c 'create role app login'
echo "alter role app password '$(cat "$file")'" | sql
[ "$(sql -c "select 1 from pg_database where datname = 'app'")" = 1 ] || sql -c 'create database app owner app'
""",
        steps=(
            ("Host and port", "127.0.0.1:{port_5432}"),
            ("Database and user", "app"),
            ("Show the password", "{cli} ssh {name} -- cat postgresql-password"),
            ("Open a SQL prompt", "{cli} ssh {name} -- -t sudo -u postgres psql app"),
        ),
    ),
)


def get_app(app_id: str) -> App | None:
    return next((app for app in APPS if app.id == app_id), None)


# --------------------------------------------------------------------------- #
# In the guest
# --------------------------------------------------------------------------- #
_SETUP = "/usr/local/sbin/app-setup"
_STATE = "/var/lib/app-setup-state"
_MARK = "APP-SETUP"

_REPORT = f"""\
report() {{
  echo "$1" > {_STATE}
  printf '\\n{_MARK} %s\\n' "$1" > /dev/ttyS0 || true
}}
"""

#: The console's file on the host is started afresh with every boot, so a guest
#: says its state again each time. Still "installing" at boot means the machine
#: was stopped part way, and cloud-init will not run the setup a second time.
_ON_BOOT = f"""\
#!/bin/sh
{_REPORT}
[ -s {_STATE} ] || exit 0
state=$(cat {_STATE})
[ "$state" = installing ] && state=failed
report "$state"
"""


def cloud_config(app: App, vm_user: str) -> dict[str, Any]:
    """The cloud-config that sets ``app`` up for ``vm_user``."""
    setup = (
        "#!/bin/sh\n"
        f"# Sets up {app.name}. Safe to run again: sudo app-setup\n"
        "set -eu\n"
        "cd /\n"
        f"APP_USER='{vm_user}'\n"
        f"{_REPORT}"
        "trap '[ $? -eq 0 ] && report ready || report failed' EXIT\n"
        "report installing\n"
        f"{app.script}"
    )
    return {
        "write_files": [
            {"path": _SETUP, "permissions": "0755", "content": setup},
            {
                "path": "/var/lib/cloud/scripts/per-boot/app-setup-state",
                "permissions": "0755",
                "content": _ON_BOOT,
            },
        ],
        "runcmd": [[_SETUP]],
    }


def state_in_console(text: str) -> AppState | None:
    """The last state a guest reported, from its serial console."""
    found = re.findall(rf"^{_MARK} (\w+)\s*$", text, re.MULTILINE)
    try:
        return AppState(found[-1]) if found else None
    except ValueError:
        return None
