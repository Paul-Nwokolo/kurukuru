# Command-line interface

`kurukuru` is the terminal client for the orchestrator. It talks to the same HTTP
API as the dashboard and has no other access to the system — no database, no
QEMU, no reaching into `~/.kurukuru`. Anything it can do, a script can do.

```
kurukuru launch web-01 --wait && kurukuru ssh web-01
```

- [Install](#install)
- [Configuration](#configuration)
- [Commands](#commands)
- [Exit codes](#exit-codes)
- [Scripting](#scripting)

## Install

From the repository root, into the backend's virtualenv:

```bash
pip install -e backend
```

That puts `kurukuru` on `PATH`. `pip install -r backend/requirements.txt` still
works for a plain backend install; the editable install is what adds the
command.

Check it:

```bash
kurukuru doctor
```

`doctor` is the first thing to run when anything looks wrong. Every line is
`PASS`, `WARN` or `FAIL`, and every failure comes with the fix:

```
PASS API: Kurukuru at http://127.0.0.1:7842
PASS kurukuru CLI: v0.1.2 on Python 3.13.7
PASS QEMU: QEMU emulator version 11.1.0 (v11.1.0-12130-ge470268ff4)
PASS Accelerator: whpx
PASS Base image: C:\Users\you\.kurukuru\qemu\base-images\noble-server-cloudimg-amd64.img
PASS Instance store: C:\Users\you\.kurukuru\qemu\instances - 35.8 GB free
PASS SSH keypair: C:\Users\you\.kurukuru\keys\id_ed25519
PASS Backend: v0.1.2 on Python 3.13.7
```

`WARN` never fails the run — a host with no accelerator is slow, not broken.
`FAIL` exits 1, and an unreachable API exits 3.

Two of its checks exist because of one external install where everything was
correct and nothing worked:

- **Application control.** On a clean Windows 11 machine, Smart App Control is
  on by default and refuses programs it does not recognise — including this
  one, which is not code-signed. `doctor` reads its state and says so. When it
  is *off* and QEMU was blocked anyway, it says that too: the same status code
  comes from an enterprise policy, and that one only an administrator can lift.
- **QEMU override.** `KURUKURU_QEMU_SYSTEM_BINARY` and `KURUKURU_QEMU_IMG_BINARY`
  replace the bundled-QEMU lookup. The 0.1.0 release note told people to set
  them; that workaround is for **0.1.0 only**, and on a later build it replaces
  a correct answer with a hardcoded path.

### Shell completion

```bash
kurukuru completion bash >> ~/.bashrc
kurukuru completion zsh  > ~/.zfunc/_iaas
kurukuru completion fish > ~/.config/fish/completions/kurukuru.fish
kurukuru completion powershell >> $PROFILE
```

## Configuration

The API URL is resolved in this order, and the first one that answers wins:

1. `--api-url http://host:7842`
2. `KURUKURU_API_URL` in the environment
3. `cli.toml` — in `~/.kurukuru`, or on a Linux install using XDG in
   `~/.config/kurukuru` ([INSTALL-LINUX.md](INSTALL-LINUX.md#where-your-data-lives))
4. `http://127.0.0.1:7842`

```toml
# ~/.kurukuru/cli.toml
api_url = "http://127.0.0.1:7842"
dashboard_url = "http://127.0.0.1:5173"   # only used by `kurukuru console`
```

The API is plain HTTP, so pointing the CLI at another host sends your token
across the network in the clear. See [SECURITY.md](SECURITY.md).

When the API cannot be reached, the CLI says which URL it tried and what to do
about it, and exits 3:

```
error: Cannot reach the API at http://127.0.0.1:7842 (ConnectError).
hint: Is the backend running? Start it with 'kurukuru serve', or point the CLI at
      another host with --api-url or $KURUKURU_API_URL.
```

## Commands

Run `kurukuru --help`, or `kurukuru COMMAND --help`, for the full option list. Every
read command takes `--json`.

### Instances

#### `kurukuru launch NAME`

```bash
kurukuru launch web-01                                  # small preset, returns immediately
kurukuru launch web-01 --wait                           # ...or block until it is Running
kurukuru launch big --cpus 4 --memory 8G --disk 40G     # explicit sizing
kurukuru launch big --preset large --disk 40G           # a preset, with one thing changed
kurukuru launch alpine --iso alpine-virt-3.21.7-x86_64.iso --disk 8G
kurukuru launch deb --image debian --wait               # or fedora; Ubuntu when not given
kurukuru launch mine --image "My own image" --wait
kurukuru launch web-01 --user-data setup.yaml           # a cloud-config for the first boot
kurukuru launch db --app postgresql --wait              # a ready-made app
```

| Option | Meaning |
|---|---|
| `--preset small\|medium\|large` | Starting point for sizing. Anything you set explicitly wins |
| `--cpus N` | vCPU count |
| `--memory` | `2G`, `2048M`, or a plain number of **MB** |
| `--disk` | `20G`, `20480M`, or a plain number of **GB** (rounded up) |
| `--mode quick\|iso\|image` | Intent. Inferred from `--iso`/`--image`; naming it makes a mismatch an error rather than a surprise |
| `--iso NAME` | Boot media, from `kurukuru isos ls`. No SSH key is injected — the console is the way in |
| `--image NAME_OR_ID` | `ubuntu`, `debian` or `fedora`, or any image from `kurukuru images ls`, by name or id |
| `--accel auto\|whpx\|tcg` | Accelerator. `auto` lets the driver choose |
| `--user-data FILE` | A cloud-config to run on first boot, or `-` for standard input. Mistakes found in it are printed as warnings; one that cannot be read is refused |
| `--app ID` | A ready-made app to set up, from `kurukuru apps`. Brings its own size unless you give one |
| `--display std\|virtio` | `virtio` is what makes a text-mode guest render on the console |
| `--wait`, `--timeout N` | Poll until Running or Error (default 600s). With `--app`, until the app is ready or failed |
| `--json` | Emit the instance record |

Without `--wait` the command prints the id and exits as soon as the request is
accepted, mirroring the API's 202. With `--wait` it shows a spinner with the
live status and exits non-zero if the instance lands in `Error`, printing the
reason the backend recorded.

Sizing is checked against what the host can actually spare, and a refusal
carries the arithmetic:

```
$ kurukuru launch too-big --memory 900G
error: Requested 921600 MB but only 10708 MB allocatable (2048 MB host reserve,
       3072 MB committed to running instances).
$ echo $?
6
```

#### `kurukuru apps`

List the ready-made apps: a machine that arrives with something set up in it.

```bash
kurukuru launch db --app postgresql --wait
kurukuru show db            # how to connect, once it is ready
```

`docker` is Docker Engine and Compose. `postgresql` is a database called `app`,
owned by a user called `app`, that programs on this computer can connect to on
the port `show` gives. Its password is in the machine, in `postgresql-password`.
`wordpress` is a WordPress site that opens in this computer's browser, at the
address `show` gives; its password is in `wordpress-password`. `kubernetes` is a
cluster of one machine (K3s), used from inside it or with `kubectl` on this
computer; `show` gives the commands. It downloads about 280 MB.

The app is installed after the instance is Running, so without `--wait` it is not
ready yet. If it fails, the machine still runs, and `show` says where the log is
and how to try again. That works after a normal stop part way through. After a
crash or a power cut, files may be damaged: if it fails again, launch a new one.

#### `kurukuru check-user-data FILE`

Look for mistakes in a cloud-config without launching anything. `-` reads
standard input.

```
$ kurukuru check-user-data setup.yaml
line 2: 'pakages' is not a cloud-init setting. Did you mean 'packages'?
line 12, timezone: Should be text. Put quotes around it.
$ echo $?
6
```

It exits 0 if it finds nothing and 6 if it finds anything, so it can guard a
script. Finding nothing does not mean the setup will work: a package may not
exist, or a command may fail.

#### `kurukuru ls`

```bash
kurukuru ls                 # live instances
kurukuru ls --all           # including terminated ones
kurukuru ls --watch         # re-render until Ctrl-C
kurukuru ls --json
```

```
NAME    STATUS   ADDRESS         SIZE      SOURCE                    AGE
web-01  Running  127.0.0.1:2200  1c/1G/5G  Ubuntu 24.04 LTS (cloud)  41s
web-02  Running  127.0.0.1:2201  2c/2G/8G  Ubuntu 24.04 LTS (cloud)  18s
```

The address includes the port because that is how a QEMU VM is reached: every
guest sits behind a loopback port forward and never has an address of its own.

`STATUS` shows `Degraded` for an instance that is Running, was expected to
publish an address, and has not — a green *Running* you cannot reach is the one
thing worth interrupting a listing for.

#### `kurukuru show NAME_OR_ID`

Everything on the record: ports, pid, accelerator, display, whether SSH was
enabled, plus the console caveat, the degraded reason and the error message when
they are set. Accepts a name or an id; a name resolves to the live instance, so
reusing a name never points a command at an old audit row.

#### `kurukuru start|stop NAME_OR_ID`

```bash
kurukuru stop web-01 --wait
kurukuru start web-01 --wait
```

Both block on the API, which blocks on the hypervisor. `--wait` additionally
polls until the reconciler has folded the hypervisor's view back into the
record, which is what a script wants before it SSHes in.

The API's refusals are printed as they arrive:

```
$ kurukuru stop web-02
error: Cannot stop an instance in state 'Stopped' (only Running instances can be stopped)
$ echo $?
5
```

Ports are pinned for an instance's whole life, so the SSH command that worked
before a stop works again after the start.

#### `kurukuru rm NAME_OR_ID`

```bash
kurukuru rm web-01              # asks, if stdout is a terminal
kurukuru rm web-01 --yes        # doesn't
kurukuru rm wedged --force --yes
```

Destroys the VM and its disk and marks the record Terminated; the row is kept as
an audit trail and the name becomes reusable.

**It never prompts when stdout is not a terminal.** A prompt a pipeline cannot
answer is a hang, so a non-interactive `rm` without `--yes` is a usage error
(exit 2) that says so, and destroys nothing.

`--force` clears the record even if the hypervisor refuses to destroy the VM.
Without it, a driver failure is reported and the row is marked `Error` — the
right default, since a record claiming Terminated while the VM still runs is a
lie. Use `--force` when the hypervisor is wedged and the row has to go anyway.

#### `kurukuru cp SOURCE DESTINATION`

```bash
kurukuru cp notes.txt web-01:notes.txt       # in; relative paths are in the home folder
kurukuru cp -r ./app web-01:/srv/            # a folder
kurukuru cp web-01:/var/log/syslog .         # out
```

Copies over SSH with `scp`, using the same key, port and login as `kurukuru ssh`.
Copying between two instances goes through this machine, in two steps.

#### `kurukuru ssh NAME_OR_ID [-- ARGS...]`

```bash
kurukuru ssh web-01                          # interactive shell
kurukuru ssh web-01 -- uname -a              # one command, its exit status is yours
kurukuru ssh web-01 -- "df -h /; free -m"
```

Builds the same command as the dashboard's *Copy SSH* — the orchestrator's
private key, the forwarded port, the cloud-init user — and hands the terminal
over to `ssh`. On POSIX the process is replaced, so job control and Ctrl-C
behave exactly as if you had typed the command yourself.

Two behaviours worth knowing:

- **It waits for the guest to really answer SSH** (up to `--timeout`, default
  30s) before connecting. On a cloud image's first boot, cloud-init regenerates
  the host keys and restarts `sshd` shortly after it first comes up;
  connections landing in that window are accepted and then dropped, which `ssh`
  reports as `kex_exchange_identification: read: Connection aborted`. Waiting
  for the banner rather than the port is what makes
  `kurukuru launch web-01 --wait && kurukuru ssh web-01` reliable.
- **Host-key checking is bypassed by default.** Every VM is `127.0.0.1:<port>`
  from a small, recycled pool, so the same address legitimately presents a
  different key for each instance that holds it — the check would prompt on
  first use and then hard-refuse forever after. `known_hosts` is pointed at the
  bit bucket instead. Pass `--strict` to keep OpenSSH's defaults.

An instance with no SSH access (an ISO install, or an image without cloud-init)
is refused with the way in:

```
$ kurukuru ssh installer
error: 'installer' has no SSH access: no key was injected (ISO installs and
       images without cloud-init cannot receive one).
hint: Use 'kurukuru console installer' instead.
```

#### `kurukuru console NAME_OR_ID`

Opens that instance's console in the dashboard (`?console=<id>`), printing the
URL and any console caveat first. `--print` prints the URL without opening a
browser. A terminal VNC client is out of scope; the framebuffer arrives over a
WebSocket the browser already knows how to render.

### Accounts

```bash
kurukuru auth user add guest    # prompts for its first password
kurukuru auth user ls
kurukuru auth user rm guest     # signed out everywhere at once
```

A viewer can look at everything and change nothing. They sign in with
`kurukuru auth login -u guest`; `kurukuru auth reset-password -u guest`, run on the
host, sets a new password. For a script that only needs to read, give it a
viewer's token.

### Projects

```bash
kurukuru projects ls
kurukuru projects create client-a -d "billable work"
kurukuru projects rename clietn-a client-a
kurukuru projects rm client-a --yes
```

```
NAME               INSTANCES  IMAGES  KEYS  AGE  DESCRIPTION
default (default)          0       1     1  39m  Everything that has not been filed anywhere else.
client-a                   1       0     0   3s  billable work
```

Scope any command to one project with the global `--project` flag or
`$KURUKURU_PROJECT`. It goes **before** the subcommand, like `--api-url`:

```bash
kurukuru --project client-a ls
kurukuru --project client-a launch web --wait     # filed under client-a
KURUKURU_PROJECT=client-a kurukuru ls
```

Unscoped means every project — what `ls` did before projects existed. A scoping
flag that defaulted to narrow would hide instances from a script that never
asked to be scoped.

A command that names an instance finds only the ones in that project, by name or
by id: `kurukuru --project scratch rm web` cannot remove a `web` filed elsewhere.
Volumes, networks and images are not narrowed this way, except in `images ls`.

**Projects group; they do not isolate.** No permission depends on a project, so
`--project` guards against mistakes and nothing else. Instance names are unique
across all projects, and the 409 says which project holds the name:

```
$ kurukuru --project training-lab launch web
error: An instance named 'web' already exists in project 'client-a'
       (state: Running). Instance names are unique across all projects.
$ echo $?
5
```

Deleting a project never deletes what is filed under it — images and key pairs
move to the default project, and live instances block the delete by name.

### Events

```bash
kurukuru events                       # everything, newest first
kurukuru events web-01                # one instance's history
kurukuru events web-01 --kind stopped
kurukuru events --limit 200 --json
kurukuru events --follow              # new ones as they happen, until Ctrl-C
kurukuru events --follow --json       # ...one JSON document per line
```

`--follow` keeps going when the backend restarts, and prints what it missed.
To wait for one VM to be ready, `launch --wait` is simpler.

```
   AGE  EVENT                                       BY
=   1m  Corrected to Stopped (record said Running)  reconciler
>   6m  Started                                     owner
#   6m  Stopped                                     owner (token: nightly)
*  32m  Provisioned at 127.0.0.1:2200               owner
+  32m  Created from Ubuntu 24.04 LTS (cloud)       owner

2026-08-12 17:50:45
  status: Running -> Stopped
  pid: 53444 -> none
```

The log records what the instance row cannot: every stop and start rather than
the most recent one, every error rather than the last, and restores — which
rewrite a disk and change no record anywhere else. **BY** is the account that
asked, and the API token if one was used. It is `reconciler` when
nobody asked: the background pass found the hypervisor disagreeing with the
record and corrected it.

The newest entry's detail is printed under the table when it has one. A
terminated instance still resolves, which is the point — its history outlives
it, until it passes the retention window.

### Networking

```bash
kurukuru net ls                                   # networks
kurukuru net modes                                # what ships, and what the rest would need
kurukuru net forwards web-01                      # what reaches this guest
kurukuru net forward web-01 18080 80              # host 18080 -> guest 80, live
kurukuru net unforward web-01 18080
```

```
ID        HOST  GUEST  PROTO  NOTE
derived   2200     22  tcp    SSH — created with the instance and pinned for its lifetime
9f2c1a4b 18080     80  tcp
```

**Forwards bind to `127.0.0.1` only** — reachable from this machine, not from
other devices on your network. A web server forwarded to port 18080 answers in
a browser here and not on your phone; that is the design, not a fault.

A forward takes effect **immediately** on a running instance — no restart — and
is replayed at the next launch. The SSH row is `derived`: it comes from the
instance's pinned port rather than the forwards table, and cannot be removed.

`kurukuru net modes` explains why bridged and host-only are unavailable and exactly
what each would require (Administrator plus the tap-windows6 driver on Windows;
root or `CAP_NET_ADMIN` plus a pre-made bridge on Linux).

Colliding ports are refused with the reason:

```
$ kurukuru net forward web-01 2250 80
error: Host port 2250 is inside the SSH port pool (2200-2299), which this system
       allocates from when it launches instances. Forwarding it would make some
       future launch fail. Pick a port outside every pool.
$ echo $?
6
```

### Volumes

```bash
kurukuru volumes create data 10G --wait
kurukuru volumes ls
kurukuru volumes attach data web-01        # instance must be stopped
kurukuru volumes detach data
kurukuru volumes rm data --yes             # deletes the data too
```

```
NAME      SIZE  STATUS    ATTACHED TO  DEVICE  AGE
data-one    1G  Attached  dbhost       vdb     50s
data-two    1G  Attached  dbhost       vdc     48s
```

A volume outlives the instances it attaches to: `kurukuru rm` on an instance
detaches its volumes and leaves them `Available` with their data. Only
`volumes rm` deletes one, and it is refused while attached.

Attach and detach need a **stopped** instance. This hypervisor removes a
hot-unplugged disk without waiting for the guest, which corrupts a mounted
filesystem — so the refusal is a real protection, not a formality:

```
$ kurukuru volumes attach data-one dbhost
error: Cannot attach a volume to 'dbhost' while it is Running. Volumes are
       attached at boot: this hypervisor removes a hot-unplugged disk without
       waiting for the guest, which corrupts a mounted filesystem. Stop the
       instance first.
$ echo $?
5
```

A new volume is unformatted, and `attach` prints the commands that finish the
job. Device names follow attach order, and that order is stable across
restarts. For anything you care about, mount by **UUID**, not by device path: `blkid /dev/vdb` gives the UUID, and a `/etc/fstab` entry written as `UUID=… /mnt/data ext4 defaults 0 2` survives a volume being detached, reordered, or moved to another instance. Device order is stable here, but the path is a position and the UUID is the disk.

### Snapshots

```bash
kurukuru snapshot create web-01 before-upgrade -d "clean install" --wait
kurukuru snapshot ls web-01
kurukuru snapshot ls web-01 --json
kurukuru snapshot restore web-01 before-upgrade --yes
kurukuru snapshot rm web-01 before-upgrade --yes
```

The instance must be **stopped**. Snapshots capture the disk at rest: this
hypervisor cannot save a running guest's memory, and taking its disk underneath
it would preserve a filesystem mid-write. A running instance gets exit 5 with
that explanation.

`restore` asks for confirmation like `rm` does, and for the same reason —
"restore" sounds like recovery, but for anything written since the snapshot it
is a deletion. `--yes` skips it; nothing prompts when stdout is not a terminal.

### Volume snapshots

```bash
kurukuru volumes snapshot create win-data before-upgrade -d "clean install" --wait
kurukuru volumes snapshot ls win-data
kurukuru volumes snapshot ls win-data --json
kurukuru volumes snapshot restore win-data before-upgrade --yes
kurukuru volumes snapshot rm win-data before-upgrade --yes
```

A **separate thing** from `kurukuru snapshot`, which captures an instance. An
instance snapshot does not include attached volumes; a volume snapshot does not
include the instance. Restoring one does not restore the other.

The volume may stay **attached** — what it may not be is held by a *running*
instance. Stop the instance and the snapshot works with the volume still
attached; a running one gets exit 5 with that explanation.

`restore` confirms by default, same as above and for the same reason.

### Several machines from one file

#### `kurukuru up [FILE]` · `kurukuru down [FILE]`

Describe the machines in `kurukuru.yaml`:

```yaml
machines:
  db:
    app: postgresql
  web:
    image: debian
    memory: 2G
    user-data: web.yaml       # beside this file
    ports:
      - 8080:80               # this computer : the machine
```

```bash
kurukuru up                   # launch what is missing, start what is stopped, wait until ready
kurukuru down                 # stop them; they keep their disks
kurukuru down --remove        # destroy them, after asking
```

| Setting | Meaning |
|---|---|
| `image`, `app`, `preset`, `cpus`, `memory`, `disk` | As the options of `launch` |
| `user-data` | A cloud-config file, looked for beside this one |
| `ports` | `HERE:THERE`, and `/udp` for UDP. A list |

- **Running `up` again is safe.** A machine that exists is left alone, even if the
  file has changed; `up` says which setting differs. Remove the machine to have it
  made again.
- **The machines get a project of their own**, named after the folder unless the
  file has a `project:` line. `down` touches nothing outside it.
- **They reach each other by name, through this computer.** `web` above connects to
  `db`, port 5432, which is the port PostgreSQL has *here*. A port the other machine
  has not opened with `ports` or its app cannot be reached. The names are given when
  a machine is made, so one added to the file later is known only to those made
  with it or after it.
- They are all launched at once. Something that needs another machine has to wait
  for it.

### Images and boot media

```bash
kurukuru images ls
kurukuru images ls --json
kurukuru images import /srv/images/mine.qcow2 --name "My image" --wait
kurukuru images import ./installer.qcow2 --no-cloud-init
kurukuru images rm "My image" --yes
kurukuru isos ls
```

`Not downloaded` marks a built-in image nobody has used yet. The first launch from
it downloads it, about 400 to 600 MB, and it is kept.

`import` is not an upload: the path is resolved on the **backend's** filesystem
and the file is copied into the image store, so the original can be moved or
deleted afterwards. `--no-cloud-init` says the guest will not consume a NoCloud
seed, which means no SSH key can be injected and instances built from it are
console-only.

Deleting an image that a live instance is backed by is refused, and the message
names the instances: every overlay holds a hard reference to its backing file,
and removing it corrupts that instance's disk irrecoverably.

ISO files are placed in the backend's ISO directory by hand (`KURUKURU_ISO_DIR`,
default `~/.kurukuru/isos`); there is no upload endpoint.

### System

```bash
kurukuru serve --port 8000 --reload
kurukuru restart
kurukuru capacity
kurukuru doctor
kurukuru version
kurukuru completion bash
```

`serve` runs uvicorn in the foreground from the backend's own directory, so the
database and `.env` resolve the same way wherever you launch it from. It is a
convenience wrapper, not a process manager: no daemonising, no PID file. Ctrl-C
stops it. It binds `127.0.0.1` by default. The API is plain HTTP, so on a LAN interface
passwords and tokens cross the network in the clear. Installing the backend as a service comes later.

`restart` is for installed builds, where the backend runs as a logon task and
there is no terminal to Ctrl-C. Settings are read once at startup, so this is
how a changed setting takes effect:

```
$ kurukuru restart
Restarting the 'Kurukuru' startup task...
Kurukuru is answering on http://127.0.0.1:7842/ again.
```

The Start Menu has the same thing as **Restart Kurukuru**. From a checkout
there is no task, and `restart` says so rather than reporting a success it did
not achieve — stop `kurukuru serve` and start it again instead.

On Linux `restart` restarts the systemd user service, `kurukuru.service`, and
waits for the backend to answer; with no service installed it says so and
points at `kurukuru service install`.

### Linux: the background service and your data

```bash
kurukuru service install     # write, enable and (re)start the systemd user unit
kurukuru service status      # installed? active? enabled? lingering?
kurukuru service uninstall   # stop and remove the unit — data untouched
kurukuru data remove         # measure, ask, then trash or rename aside
```

Linux only; on Windows each says that the installer and uninstaller do these
jobs. `service install` installs the `kurukuru` you ran it with, by absolute
path, and is safe to re-run after an upgrade. It reports whether lingering is
on, because without it the service stops when you log out. Where the system
gives your session too little time to shut VMs down, as Ubuntu does, it offers
to raise the limit with `sudo`; without a terminal it only says so.

`data remove` refuses while the backend is running, lists what is in the state
directory with a size against each kind of thing, and asks (default No). It
moves the tree to the trash (`gio trash`, then `trash-put`) or, with no trash,
renames it to `<dir>.removed-<timestamp>` and prints the `rm -rf` for you.
It never deletes anything. Details: [INSTALL-LINUX.md](INSTALL-LINUX.md).

`capacity` shows what the host can still give:

```
RESOURCE  TOTAL  COMMITTED  ALLOCATABLE  MAX/INSTANCE
vCPU         14          3           25            14
memory    15.5G         3G        10.5G         10.5G
disk       473G        13G          35G           35G
```

vCPU *allocatable* exceeds the core count because vCPUs timeshare; no single
instance may exceed `MAX/INSTANCE`. Disk *allocatable* is free space, not total
minus committed — qcow2 overlays are sparse, so committed size is not consumed
space.

## Exit codes

| Code | Meaning | Typical cause |
|---:|---|---|
| 0 | Success | |
| 1 | Failure | The instance landed in `Error`; a 5xx from the API |
| 2 | Usage error | Unknown flag, contradictory options, a confirmation that cannot be asked for |
| 3 | API unreachable | The backend is not running, or `--api-url` points somewhere else |
| 4 | Not found | No instance or image by that name or id (API 404) |
| 5 | Conflict | Wrong state for the operation — stopping a stopped VM (API 409) |
| 6 | Invalid | Validation failure or a capacity refusal (API 422), or mistakes found by `check-user-data` |
| 7 | Timed out | `--wait` gave up. Nothing was cancelled; the instance may still be starting |

7 is deliberately distinct from 1: "still provisioning" and "broken" call for
different reactions in a script.

## Scripting

Three rules hold everywhere:

- `--json` writes JSON to stdout and **nothing else**. Progress, spinners,
  warnings and errors always go to stderr, so a pipe stays clean even while a
  human watches it.
- Colour and spinners disable themselves when the output is not a terminal, or
  when `NO_COLOR` is set.
- Nothing prompts when stdout is not a terminal.

The `--json` document is the API's own, unreshaped — [API.md](API.md) is the
reference for both.

### Launch a fleet, wait, collect the addresses

`launch --wait` blocks, so a loop of them provisions one VM at a time. To start
several at once, fire them all off first and wait afterwards — `launch` without
`--wait` returns as soon as the request is accepted:

```bash
#!/usr/bin/env bash
set -euo pipefail

settle() {                       # wait for one instance, already launched
  local name=$1 status
  while true; do
    status=$(kurukuru show "$name" --json | jq -r .status)
    case $status in
      Running) return 0 ;;
      Error)   kurukuru show "$name" >&2; return 1 ;;
      *)       sleep 3 ;;
    esac
  done
}

for n in 1 2 3; do
  kurukuru launch "web-0$n" --preset small >/dev/null   # 202, provisions in parallel
done

for n in 1 2 3; do
  settle "web-0$n" || { echo "web-0$n failed to start" >&2; exit 1; }
done

kurukuru ls --json | jq -r '.[] | select(.status=="Running") |
  "\(.name)\t\(.ip_address):\(.ssh_port)"'
```

For a single instance, `--wait` does all of that:

```bash
kurukuru launch web-01 --preset small --wait
```

### Run a command on every instance

```bash
for name in $(kurukuru ls --json | jq -r '.[] | select(.ssh_enabled) | .name'); do
  echo "== $name"
  kurukuru ssh "$name" -- uptime
done
```

### Tear down everything

```bash
kurukuru ls --json | jq -r '.[].name' | while read -r name; do
  kurukuru rm "$name" --yes
done
```

### Branch on the exit code

```bash
if kurukuru launch web-01 --wait; then
  kurukuru ssh web-01 -- 'cloud-init status --wait'
else
  case $? in
    6) echo "too big for this host — check: kurukuru capacity" ;;
    7) echo "still coming up — check: kurukuru show web-01" ;;
    *) kurukuru show web-01 ;;
  esac
fi
```

### PowerShell

Windows PowerShell 5.1's `ConvertFrom-Json` reads pipeline input line by line,
so multi-line JSON has to be joined first. This is a PowerShell quirk, not a
CLI one:

```powershell
$instances = (kurukuru ls --json | Out-String) | ConvertFrom-Json
$instances | Where-Object status -eq 'Running' |
  Select-Object name, ip_address, ssh_port
```

PowerShell 7 pipes it directly:

```powershell
kurukuru ls --json | ConvertFrom-Json | Select-Object name, status
```

PowerShell also renders anything on stderr as an error record. That is what the
spinner and warnings are; redirect with `2>$null` when it gets in the way.
