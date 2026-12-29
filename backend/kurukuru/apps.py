"""
Ready-made apps: a VM that arrives with something already set up in it.

An app is a cloud-config of ours, merged between the login and the user's own
user-data. It runs one script on first boot. The guest then says how that went
by writing a line to its serial console, which QEMU already copies to a file on
the host, so there is no port to open and nothing in the guest that can call us.

What the guest writes there is only ever shown as a status. A guest can lie in
it, about itself, and gains nothing.

Scripts install from Ubuntu's own archive, whose packages apt verifies. Anything
else an app downloads is checked against a pinned checksum.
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
    #: Where to start looking for a free port here, if not at the same number.
    #: Below 1024 an ordinary user on Linux may not listen.
    host: int | None = None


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
    # A machine stopped between unpacking and configuring refuses every install
    # until this is done. Nothing to do on a first run.
    "dpkg --configure -a || true\n"
    "apt update\n"
)

#: ``fetch URL SHA256 FILE``. FILE appears only once it is whole and is what was
#: expected, so a script run again can take its presence to mean that.
_FETCH = """\
fetch() {
  [ ! -e "$3" ] || return 0
  curl -fsSL --retry 3 -o "$3.part" "$1"
  echo "$2  $3.part" | sha256sum -c -
  mv "$3.part" "$3"
}
"""

#: Checked against the SHA-1 wordpress.org publishes, which is all it publishes.
#: A site updates itself afterwards, so this is only where a new one starts.
_WORDPRESS = ("7.2", "acacf7a3a824549863e0815ad0f6b2733af8e57483957d44144bf1ba0fa8fc40")

#: Version, then the program and its container images, from the release's own
#: sha256sum-amd64.txt.
_K3S = (
    "v1.37.4%2Bk3s1",
    "ad6b0a993104a25431e33689048daa021c446e0dbe084da22ab3efe4cea65107",
    "9bd1081c012605c23abab108706f6b6e6a21901018c7525ae189893dbfe7dc08",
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
    App(
        id="wordpress",
        name="WordPress",
        summary="A WordPress site to build or test on, open in this computer's browser.",
        cpus=1,
        memory_mb=1024,
        disk_gb=10,
        # 8080 in the guest too: WordPress calls its own address, and that only
        # works from inside if the port is the same on both sides.
        ports=(AppPort(8080, "WordPress"),),
        script=_APT + _FETCH + f"version={_WORDPRESS[0]}\nsha256={_WORDPRESS[1]}\n" + r"""site=/var/www/wordpress
apt install -y apache2 libapache2-mod-php mariadb-server \
  php-cli php-curl php-gd php-intl php-mbstring php-mysql php-xml php-zip
if [ ! -e "$site/wp-load.php" ]; then
  rm -rf "$site" /var/www/new
  mkdir /var/www/new
  fetch "https://wordpress.org/wordpress-$version.tar.gz" "$sha256" /var/www/new.tar.gz
  tar -xzf /var/www/new.tar.gz -C /var/www/new --no-same-owner
  chown -R www-data: /var/www/new/wordpress
  mv /var/www/new/wordpress "$site"
  rm -rf /var/www/new /var/www/new.tar.gz
fi

# The site signs in to the database as the system user it runs as, so there is
# no database password.
systemctl enable --now mariadb
mariadb -e "create database if not exists wordpress character set utf8mb4;
  create user if not exists 'www-data'@'localhost' identified via unix_socket;
  grant all on wordpress.* to 'www-data'@'localhost'"

if [ ! -s "$site/wp-config.php" ]; then
  {
    cat << 'END'
<?php
define( 'DB_NAME', 'wordpress' );
define( 'DB_USER', 'www-data' );
define( 'DB_PASSWORD', '' );
define( 'DB_HOST', 'localhost' );
define( 'DB_CHARSET', 'utf8mb4' );
define( 'DB_COLLATE', '' );
// The address is the one it was asked for: the port outside this machine is
// not known in here, and changes when the machine is cloned.
$host = $_SERVER['HTTP_HOST'] ?? '';
if ( ! preg_match( '/^[A-Za-z0-9.-]+(:[0-9]+)?$/D', $host ) ) {
	$host = 'localhost:8080';
}
define( 'WP_HOME', 'http://' . $host );
define( 'WP_SITEURL', WP_HOME );
define( 'FS_METHOD', 'direct' );
define( 'DISABLE_WP_CRON', true ); // /etc/cron.d/wordpress runs it.
END
    for key in AUTH_KEY SECURE_AUTH_KEY LOGGED_IN_KEY NONCE_KEY \
      AUTH_SALT SECURE_AUTH_SALT LOGGED_IN_SALT NONCE_SALT; do
      echo "define( '$key', '$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')' );"
    done
    cat << 'END'
$table_prefix = 'wp_';
if ( ! defined( 'ABSPATH' ) ) {
	define( 'ABSPATH', __DIR__ . '/' );
}
require_once ABSPATH . 'wp-settings.php';
END
  } > "$site/wp-config.new"
  chown www-data: "$site/wp-config.new"
  chmod 640 "$site/wp-config.new"
  mv "$site/wp-config.new" "$site/wp-config.php"
fi
echo "*/5 * * * * www-data php $site/wp-cron.php > /dev/null 2>&1" > /etc/cron.d/wordpress

echo 'Listen 8080' > /etc/apache2/ports.conf
# DirectoryIndex: Apache's own list starts with index.html, and a missing one falls
# back to /index.php, which sends /wp-admin/ to itself for ever.
cat > /etc/apache2/sites-available/wordpress.conf << END
<VirtualHost *:8080>
  DocumentRoot $site
  <Directory $site>
    AllowOverride All
    Require all granted
    DirectoryIndex index.php
    FallbackResource /index.php
  </Directory>
</VirtualHost>
END
for dir in /etc/php/*/apache2/conf.d; do
  printf 'upload_max_filesize = 64M\npost_max_size = 64M\n' > "$dir/90-wordpress.ini"
done
a2dissite -q 000-default
a2ensite -q wordpress
a2enmod -q rewrite
systemctl enable apache2
systemctl restart apache2

home=$(getent passwd "$APP_USER" | cut -d: -f6)
file="$home/wordpress-password"
[ -s "$file" ] || (umask 077; od -An -N16 -tx1 /dev/urandom | tr -d ' \n' > "$file")
chown "$APP_USER:" "$file"
cat > /usr/local/lib/wordpress-install.php << 'END'
<?php
define( 'WP_INSTALLING', true );
function wp_new_blog_notification() {} // There is no mail here to send it by.
require '/var/www/wordpress/wp-load.php';
require ABSPATH . 'wp-admin/includes/upgrade.php';
if ( ! is_blog_installed() ) {
	wp_install( 'My site', 'admin', 'admin@example.com', false, '', trim( stream_get_contents( STDIN ) ) );
}
END
runuser -u www-data -- php /usr/local/lib/wordpress-install.php < "$file"
curl -fsSL http://localhost:8080/wp-admin/ | grep -q user_login
""",
        steps=(
            ("Open the site", "http://127.0.0.1:{port_8080}"),
            ("Manage it", "http://127.0.0.1:{port_8080}/wp-admin/"),
            ("User name", "admin"),
            ("Show the password", "{cli} ssh {name} -- cat wordpress-password"),
        ),
    ),
    App(
        id="kubernetes",
        name="Kubernetes",
        summary="A one-machine Kubernetes cluster (K3s) to learn and test on.",
        cpus=2,
        memory_mb=2048,
        disk_gb=20,
        ports=(AppPort(6443, "Kubernetes"), AppPort(80, "Kubernetes web", host=8080)),
        script=_FETCH
        + f"release=https://github.com/k3s-io/k3s/releases/download/{_K3S[0]}\n"
        + f"program={_K3S[1]}\nimages={_K3S[2]}\n"
        + r"""fetch "$release/k3s" "$program" /usr/local/bin/k3s
chmod 755 /usr/local/bin/k3s
ln -sf k3s /usr/local/bin/kubectl
dir=/var/lib/rancher/k3s/agent/images
mkdir -p "$dir" /etc/rancher/k3s
fetch "$release/k3s-airgap-images-amd64.tar.zst" "$images" "$dir/k3s.tar.zst"
touch "$dir/.cache.json" # Load them once, not at every boot.

# The node keeps its name when the machine is cloned. Under a new one the
# cluster would wait for the old node, and everything on it, to come back.
cat > /etc/rancher/k3s/config.yaml << END
node-name: kubernetes
write-kubeconfig-mode: "0640"
write-kubeconfig-group: "$(id -gn "$APP_USER")"
END
cat > /etc/systemd/system/k3s.service << 'END'
[Unit]
Description=Lightweight Kubernetes
Documentation=https://k3s.io
Wants=network-online.target
After=network-online.target

[Service]
Type=notify
ExecStartPre=-/sbin/modprobe br_netfilter
ExecStartPre=-/sbin/modprobe overlay
ExecStart=/usr/local/bin/k3s server
KillMode=process
Delegate=yes
LimitNOFILE=1048576
LimitNPROC=infinity
LimitCORE=infinity
TasksMax=infinity
TimeoutStartSec=0
Restart=always
RestartSec=5s

[Install]
WantedBy=multi-user.target
END
systemctl daemon-reload
systemctl enable k3s
systemctl restart k3s

# Up when the cluster's own web server, the last part to start, answers at all:
# "not found" on a new cluster, and whatever the user put there on an old one.
address=$(hostname -I | cut -d ' ' -f 1)
tries=0
until kubectl wait --for=condition=Ready node/kubernetes --timeout=5s > /dev/null 2>&1 &&
  curl -s -m 5 -o /dev/null "http://$address/"; do
  tries=$((tries + 1)); [ "$tries" -lt 150 ]; sleep 2
done
""",
        steps=(
            ("Look at the cluster", "{cli} ssh {name} -- kubectl get pods -A"),
            ("Copy its access file here", "{cli} cp {name}:/etc/rancher/k3s/k3s.yaml kubeconfig.yaml"),
            (
                "Use it from this computer",
                "kubectl --kubeconfig kubeconfig.yaml "
                "--server https://127.0.0.1:{port_6443} get nodes",
            ),
            ("Where your Ingresses answer", "http://127.0.0.1:{port_80}"),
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
