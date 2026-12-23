# Handoff

Where the work stands, for whoever picks it up next, on either laptop. A Claude
session on one machine cannot see the chats on the other; this file is what
they share. Read it first. Before stopping, rewrite it (do not append) and push.

**This repository is public: no names, addresses, passwords or tokens.**

_Updated 2026-12-23, on the Windows laptop._

## Now

- Published: **0.1.5**. Next: **0.2.0**. Nothing is tagged.
- Pull request #3 is squash-merged into `main`. Its branch, `phase-20-0.1.6`, is
  kept so the other laptop can switch to it, and has the same content. **Do not
  commit to it**: start new work with `git switch main && git pull`, then a new
  branch.
- In it: every Phase 19 finding fixed except 37 and 39, a verified base image,
  events that record who asked, and viewer accounts.

## Next, on the Linux laptop

[LINUX_LAPTOP_TESTS.md](LINUX_LAPTOP_TESTS.md), items 1 to 4. They decide whether
0.2.0 can be released and whether Linux can be called supported. The clean
shutdown at logout has only been tested in WSL without KVM.

## Next, on the Windows laptop

ROADMAP items 4 (install without Python) and 5 (explain the memory figures).

## Results from the other machine

None yet.

## Waiting for the maintainer

- When to release 0.2.0.
