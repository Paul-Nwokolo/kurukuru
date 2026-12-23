# Roadmap

What is next, and what has been considered and set aside. Forward-looking —
`docs/history/ROADMAP_v2.md` is the archived plan from the phase work and is
kept for the record rather than followed.

Nothing here is a commitment to a date. The ordering is by what unblocks what.

---

## 0.2.0

### 1. ~~Upgrade FastAPI, and Starlette with it~~ — done in 0.1.4, smaller than planned

The premise here was that every Starlette fix sat behind a FastAPI major bump.
FastAPI has no major to bump — it is still 0.x — and its Starlette ceiling rose
through minor releases. The one advisory reachable in this application
(PYSEC-2026-1942, the quadratic `Range` parse on the dashboard's asset route) is
fixed at Starlette 0.49.1, which FastAPI admits from 0.120.1. So 0.1.4 ships
FastAPI 0.120.4 + Starlette 0.49.3 and stops there.

Five Starlette advisories fixed only in 1.x remain, each assessed unreachable;
the table and the reasoning are in [DECISIONS #65](DECISIONS.md). A move to
Starlette 1.x is no longer a security item. If it is ever taken, take it for
its own reasons, and expect it to be the major upgrade this section used to
describe.

### 2. Roles

What stands between this and being runnable anywhere other than loopback. Today
every account is a full administrator of every VM, and there is no honest way
to expose that beyond a reverse proxy on a trusted network, which is what
SECURITY.md says. The other half of this item, an event log that records who
asked, is done ([DECISIONS #84](DECISIONS.md)).

What needs deciding before any code: which roles (a read-only viewer is the
obvious first), whether they apply to the whole install or per project, and
whether an API token can carry less than its owner.

---

### 3. ~~Verify the base image against Ubuntu's published checksum~~ — done

Against Canonical's signature, the strongest of the options considered here
([DECISIONS #83](DECISIONS.md)).

### 4. An install path for a machine with no Python

`pip install kurukuru` covers "script-based" only for someone who already has
Python. The people this tool is for often do not, and telling them to install a
language runtime before they can install a VM manager is a strange first step.

The shape other CLI tools use is a PowerShell one-liner that fetches a small
script, which downloads the release artefact and unpacks it into the user's
profile — no elevation, no runtime prerequisite. The pieces already exist: the
release publishes a self-contained build and a SHA-256 beside it, and the
installer needs no administrator rights.

Two things to get right rather than fast. The script must verify the checksum
it just downloaded, or it is a worse supply chain than the installer it
replaces. And `irm ... | iex` asks people to pipe a URL into a shell, so the
script wants to be short enough to read and served from somewhere the project
controls.

### 5. Say what the resource footprint actually is

**Low priority, raised by a real user.** The first external installer reported
the memory use as alarming. The number shown was a 106 MB working set, which is
ordinary for a background service — but they had also been given a 2.2 TB
*virtual memory* figure by an AI assistant, which is address-space reservation
and normal for any modern process, and had no way to tell which number meant
what.

Nothing is wrong with the product here. The gap is that Settings and `doctor`
report raw process statistics and leave the interpreting to the reader, and raw
process statistics are exactly the thing a non-specialist cannot interpret. A
plain sentence — "typically under 150 MB while idle" — turns a number that
needs expertise into one that does not.

Worth measuring before writing, so the figure is a fact rather than a guess.

### 6. ~~Narrow the Linux/KVM open questions on CI's nested KVM~~ — overtaken

Phase 19 answered all eight on bare metal instead. What still needs that
machine is in [LINUX_LAPTOP_TESTS.md](LINUX_LAPTOP_TESTS.md).

## Considered, not scheduled

Suggestions from an external backend review. Logged with what they would be
worth so the reasoning is not re-derived, and so a "no" does not read as
"nobody thought about it".

### Cloud-init dry-run and validation

**The idea.** `POST /cloud-init/validate` — accept `user-data`, merge it with
the system defaults, and validate the result before anything is provisioned.

**Why it is worth doing.** The debugging loop for `user-data` is genuinely
awful and it is the sharpest edge left in the launch flow: you launch, wait for
a boot, SSH in, and read `/var/log/cloud-init-output.log` to discover a typo in
`write_files`. Minutes per iteration for a mistake a schema check catches
instantly. Of the three suggestions this is the one with the clearest value,
because it removes a wait rather than adding a capability.

**What makes it non-trivial.** Validating properly means the `cloud-init`
schema, and `cloud-init` is a Linux package — it is not present on a Windows
host and cannot be assumed on any host. So this is either a vendored copy of
the schema that will drift from whatever the guest actually runs, or a
best-effort YAML-and-shape check that risks passing something the guest then
rejects. A validator that says "fine" and is wrong is worse than no validator,
because it moves the same failure later while adding confidence. Worth doing
once there is an answer to which schema is being validated against.

### An event stream for CI

**The idea.** SSE or a WebSocket at `/events/stream`, broadcasting what
`record_event()` already writes, so a script can block on "instance is Running"
instead of polling every few seconds.

**Why it is worth doing.** Provisioning from a script is a real use of this, and
`while true; sleep 5` is the current answer. A stream would make integration
tests react the moment a VM is ready rather than up to a poll interval later.

**What it needs first.** The events table is the natural source, and the
plumbing largely exists — `record_event()` is already the single writer. The
open question is what happens to a subscriber that stops reading: a local tool
with one user is exactly where an unbounded buffer goes unnoticed until it is a
memory leak. Not hard, but not free either, and polling loopback every three
seconds costs approximately nothing today, which is why this is behind
cloud-init validation.

### Linked clones

**The idea.** `qemu-img create -b base.qcow2 overlay.qcow2` so a clone is an
overlay rather than a copy — instant, and nearly free on disk.

**The appeal is real.** Ten VMs from a template in the time it takes to write
ten qcow2 headers, and a five-node environment that can be torn down and rebuilt
in seconds rather than minutes. For anyone testing a playbook against a cluster
that is a qualitative difference, not a saving.

**And it is still refused, for the reason it was refused in Phase 11.** A
backing chain means the clone does not own its own disk. Delete or terminate the
source and every clone built on it is silently corrupted — not refused, not
warned about: corrupted, discovered later, at a moment of the filesystem's
choosing. The qcow2 header records the backing file as *the absolute path it was
created with*, which is why the state-directory rename needed a repair pass at
all (DECISIONS #54's neighbourhood), and it is why a chain is a durable
commitment rather than an implementation detail.

`test_the_clone_disk_is_flattened_not_chained` exists to keep that decision from
being quietly reversed by someone who notices the copy is slow. The copy *is*
slow. That is the price of a clone that survives its parent.

**What would change the answer.** Not performance — a safety story. Reference
counting that refuses to terminate a source with live descendants, or a
promote-on-delete pass that flattens dependants before the parent goes, plus a
UI that shows the relationship so "delete" is never a surprise. That is a
feature with a data-loss failure mode, so it needs designing rather than
enabling, and it should arrive with roles and audit rather than before them.

---

## Not planned

See the README's non-goals. In short: not a VirtualBox replacement, not a
container runtime, not multi-tenant. The target is one machine with
cloud-shaped ergonomics, and most requests that do not fit are requests for a
different product.
