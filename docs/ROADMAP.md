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

### 2. ~~Roles~~ — a read-only viewer, done

With an event log that records who asked ([DECISIONS #84, #85](DECISIONS.md)).
Not done, and waiting for somebody to need it: a second administrator, and
permissions per project.

### 3. ~~Verify the base image against Ubuntu's published checksum~~ — done

Against Canonical's signature, the strongest of the options considered here
([DECISIONS #83](DECISIONS.md)).

### 4. ~~An install path for a machine with no Python~~ — done

The installer already needed no Python; what was missing was one command to get
it, `install.ps1` ([DECISIONS #87](DECISIONS.md)).

### 5. ~~Say what the resource footprint actually is~~ — done

It was not shown anywhere, so people read Task Manager. Settings and `doctor` now
give the program's own memory and the VMs' separately.

### 6. ~~Narrow the Linux/KVM open questions on CI's nested KVM~~ — overtaken

Phase 19 answered all eight on bare metal instead. What still needs that
machine is in [LINUX_LAPTOP_TESTS.md](LINUX_LAPTOP_TESTS.md).

## After 0.2.0

In this order. A release waits until there is enough here to be worth upgrading
for.

1. ~~Ready-made apps: Docker, PostgreSQL, WordPress and a small Kubernetes~~, done
   ([DECISIONS #93](DECISIONS.md)).
2. ~~More systems to choose from: Debian and Fedora, downloaded and verified~~, done
   ([DECISIONS #96](DECISIONS.md)).
3. ~~Several machines described in one file and started together~~, done
   ([DECISIONS #98](DECISIONS.md)).
4. ~~Linux as a supported host~~, done for Ubuntu 26.04 with KVM
   ([DECISIONS #99](DECISIONS.md)).

## Considered, not scheduled

Suggestions from an external backend review. Logged with what they would be
worth so the reasoning is not re-derived, and so a "no" does not read as
"nobody thought about it".

### ~~Cloud-init dry-run and validation~~ — done

`POST /user-data/check`, the launch form and `kurukuru check-user-data`. The
question it waited for, which rules to check against, is answered in
[DECISIONS #90](DECISIONS.md): cloud-init's own, as warnings.

### ~~An event stream for CI~~ — done

`GET /events/stream` and `kurukuru events --follow`. What happens to a
subscriber that stops reading: it is disconnected 200 events behind, and picks up
from the table ([DECISIONS #91](DECISIONS.md)).

### Asking a Windows guest to shut down through the QEMU guest agent

**The idea.** A locked Windows guest, or one with unsaved work, ignores the power
button and is killed. The guest agent shut down both cleanly, 3 of 3 each
([PORTABILITY.md](PORTABILITY.md)).

**Proposed.** Give Windows guests the agent's serial port. On a stop, press the power
button twice as now, and ask the agent only if the guest is still up some seconds
later. An ordinary stop, and a guest without the agent, then behave as they do today.

**To settle first.** Each guest needs the agent installed by hand, so the docs and
the instance page must say so. It adds a device to existing Windows guests. The
channel lets whoever can open it run commands in the guest as the system account, so
it must be closed to other accounts on the computer, on Windows hosts too. WHPX is
not measured.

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
