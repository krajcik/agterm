# Codex ticket worker

Start one Vikunja Backlog ticket in its own Git worktree and nearby agterm Session running Codex.

## What it does

`agt-ticket start ID` validates the current Git repository and its `.veans.yml`, finds the configured
view's single `Backlog` bucket, and accepts only an open ticket in that bucket. It creates the canonical
branch `agt/p<project>-<index>` and sibling worktree `<main>-worktrees/p<project>-<index>`, claims the
ticket from that worktree, then starts Codex in a Session immediately after the caller.

Success is reported only after one delayed `agtermctl tree` check sees the new Session realized with
Codex in the foreground. Ticket titles, descriptions, and comments are never used in paths, names, or
process arguments.

## Requirements

- agterm 0.8.0 or later. This recipe uses `session new --after`, which shipped in 0.8.0.
- Python 3.10 or later, using only the standard library.
- Git, `veans`, and the Codex CLI on `PATH`.
- A repository-root `.veans.yml` whose root `project_id` and `view_id` are positive integers. The file
  must also be available in a newly created Git worktree so `veans claim` can run there.

## Setup

Keep the source in this Git checkout and expose the global command with a symlink:

```sh
mkdir -p "$HOME/bin"
ln -s "$PWD/cookbook/codex-ticket-worker/agt-ticket.py" "$HOME/bin/agt-ticket"
```

Add `$HOME/bin` to `PATH` if it is not already there. If `agtermctl` is elsewhere, set `AGTERMCTL` to
its executable path before invoking `agt-ticket`.

Run the bundled public-CLI smoke check after installation or local edits:

```sh
cookbook/codex-ticket-worker/smoke.py
```

## Usage

Run the command inside a clean, named Git branch in an agterm Session:

```sh
agt-ticket start 33
agt-ticket start '#33'
agt-ticket start CHECKAVTO-129
```

Exit 0 means the Codex Session was confirmed running. Exit 1 is an operational safe stop, with the last
confirmed stage and identifiers on stderr. Invalid operations, missing IDs, malformed IDs, and extra
arguments print `usage: agt-ticket start ID` and exit 2.

## How it works

The CLI reads only `project_id` and `view_id` from `.veans.yml`; it delegates all HTTP access to
`veans`. Before any creation it verifies the configured Backlog bucket, ticket, clean caller, branch,
canonical path, branch registration, worktree registration, and a per-worker directory lock under the
Git common directory.

The mutation order is fixed: `git worktree add`, `veans claim` from that worktree, then `agtermctl
session new`. The Session command is produced with `shlex.join` from the absolute Codex path, `-C`, the
canonical worktree, and a fixed ticket-ID-only prompt. The lock records its PID and start time and is
removed only by the process that created it on normal or handled-signal exit.

## Limits

This tracer bullet creates new workers only. Any existing canonical branch, path, registration, or lock
is a safe stop; resume and classification belong to the next increment. A stale lock is reported for
manual inspection and is never removed automatically.

Creating a worker changes real state: it adds a branch and worktree, claims the Vikunja ticket, and
opens a Session. A failure after any of those steps preserves the confirmed state and reports it; the
recipe never removes worktrees, deletes branches, reverses claims, closes Sessions, stashes, fetches,
pulls, rebases, or otherwise rolls back automatically.

The bucket request deliberately reads one page of up to 1000 items and refuses an incomplete response.
There must be exactly one `Backlog` bucket in the configured view. Interactive selection, existing-worker
resume, cleanup, and finish commands are outside this recipe.
