# Kurukuru for Claude Code

Gives Claude a Linux machine of its own, on your computer. Claude creates a
virtual machine, installs and runs things in it, copies the results back, and
removes it. No cloud account and no bill.

Ask for it in your own words:

- "Try this install script in a VM first."
- "Does this project build on a clean Ubuntu?"
- "Set up Postgres and Redis in a VM and run the tests against them."
- "Snapshot it, then try the upgrade. Roll back if it breaks."

Or type `/kurukuru:sandbox` followed by the task.

## Before you start

1. Install [Kurukuru](https://github.com/Paul-Nwokolo/kurukuru), **newer than
   0.2.0**, and start it. It supports Windows; see its README for the rest.
2. Sign in once in a terminal, so that Claude never sees your password:
   `kurukuru auth login`

## Install

```
claude plugin marketplace add Paul-Nwokolo/kurukuru
claude plugin install kurukuru@kurukuru
```

## What Claude can touch

Claude's machines go in a Kurukuru project called `claude`, and it is told to put
`--project claude` on every command. Kurukuru then refuses to find machines in
any other project, so a mistaken name cannot stop or delete one of yours. This
guards against mistakes. It is not a permission: the command line itself can
still reach everything your sign-in can.

These run without asking: listing Claude's machines, stopping and removing them,
and their snapshots.

These ask you first, unless you allow them:

- `launch`, because a machine takes memory and disk space.
- `ssh` and `cp`, because they can carry your files into a machine that has
  internet access, and because options given to `ssh` can run programs on your
  computer.

To stop being asked, choose "don't ask again" when Claude asks.

A machine is separate from your files, but not from your network: it can reach
the internet, and programs listening on your computer. Do not use it to study
malware.

## Privacy

The plugin is instructions and nothing else. It has no server, collects nothing,
and sends nothing anywhere. What Claude reads from a machine becomes part of your
conversation, like the output of any other command.
