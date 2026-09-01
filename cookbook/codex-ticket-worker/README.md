# Codex ticket worker

Choose a Vikunja Backlog or Todo ticket and run it in an isolated Codex worktree and agterm Session.

## What it does

`agt-ticket start [ID]` starts or resumes one deterministic worker. With an ID it goes straight to that
ticket. Without an ID it opens the blocking native agterm picker with one flat list of open Backlog and
Todo tickets; Backlog comes first, and each bucket is ordered from newest to oldest ticket. Each row
shows the source bucket and the tracker writes that selection approves. If the configured view has no
`Backlog` bucket, the command creates it only after a ticket is selected.

The worker identity is always `<project>-<index>`, using a filesystem-safe form of the main worktree
name, with branch `agt/<project>-<index>` and sibling worktree `<main>-worktrees/<project>-<index>`.
Its Session is named `<project> #<index>`. The command reconstructs progress from Vikunja, Git, and the
live agterm tree, so retries do not need a state file and do not create duplicate workers.
In a new Session it launches interactive Codex, types a one-line Russian draft prompt, and leaves it
unsubmitted for you to edit or send.

## Requirements

- agterm 0.23.0 or later. This recipe uses the blocking native picker and reads `tree.realized` and
  `tree.foreground`.
- Python 3.10 or later, using only the standard library.
- Git, `veans`, and the Codex CLI on `PATH`.
- A repository-root `.veans.yml` with positive integer `project_id`, `view_id`, and `buckets.todo`
  values. A tracked file arrives through Git; an untracked local file is copied into each worker and
  added to the repository-local exclude list.
- Permission to list buckets and create a `Backlog` bucket when it is absent. Its ID is discovered
  through `veans api`; duplicate `Backlog` buckets are rejected, and the Todo ID comes from `.veans.yml`.

## Setup

Keep the source in this Git checkout and expose the global command with a symlink:

```sh
mkdir -p "$HOME/bin"
ln -s "$PWD/cookbook/codex-ticket-worker/agt-ticket.py" "$HOME/bin/agt-ticket"
```

Add `$HOME/bin` to `PATH` if needed. Set `AGTERMCTL` when `agtermctl` is installed outside `PATH`.

Run the public-CLI smoke check after installation or local edits:

```sh
cookbook/codex-ticket-worker/smoke.py
```

## Usage

Run inside an agterm Session:

```sh
agt-ticket start
agt-ticket start 33
agt-ticket start '#33'
agt-ticket start PROJECT-129
```

The no-ID form offers only unfinished tasks whose single membership in the configured view is either
Backlog or Todo. Picker cancellation, an empty list, or an unknown result exits 1 without changing
Vikunja, Git, or agterm. Selecting a row, or supplying an ID directly, approves creating a missing
Backlog bucket, claiming the ticket, adding its branch label, and allowing Codex to comment and move it
to In Review.

Exit 0 means a new Codex Session was confirmed or an existing one was selected. Exit 1 is an operational
safe stop with the last confirmed state on stderr. Invalid syntax prints `usage: agt-ticket start [ID]`
and exits 2.

## How it works

For a new Backlog or Todo ticket, the caller must be on a named branch. The command creates the canonical
worktree from the caller's committed local HEAD, ignoring staged, unstaged, and untracked caller changes.
It then runs `veans claim` inside the worker and creates a Session with Codex bound through
`session new --command`. Codex starts through login zsh so hooks and commands receive the user's profile
`PATH`; `exec` keeps Codex as the Session's foreground process. After confirming Codex is in the
foreground, the command types the Russian draft into that exact Session without Enter. Existing Sessions
are selected without typing the prompt again.

A tracked root `.veans.yml` must match HEAD so picker lookup and worker claiming cannot resolve different
projects. An untracked root `.veans.yml` is added to the shared Git `info/exclude` and copied into the
worker, so both worktrees stay clean and `veans` resolves the same project from either one.

On every retry, the command holds a per-worker directory lock and compares the ticket bucket and exact
`veans:branch:` label with `git worktree list --porcelain` and the live agterm tree:

- Backlog or Todo with the canonical worktree resumes at `veans claim`.
- In Progress with the exact canonical label reuses its worktree, or restores a missing worktree from
  the existing branch.
- `Doing` is accepted as the common display-name alias for In Progress. If `veans claim` cannot infer a
  branch inside a linked worktree, the command adds the canonical branch label explicitly; a confirmed
  canonical worktree lets the next retry finish that partial claim.
- A single realized Session at the canonical worktree with Codex in the foreground is selected instead
  of creating another one.
- In Review, Done, Scrapped, conflicting labels, stale Git registrations, occupied paths, a non-Codex
  Session, or multiple matching Sessions stop with diagnostics and no repair or cleanup.

Safe stops print the concrete worker identity and these read-only inspection commands with its values:

```sh
veans show '#33'
git branch --list agt/agterm-33
git worktree list --porcelain
ls -ld /path/to/main-worktrees/agterm-33
agtermctl tree --json --window "$AGTERM_WINDOW_ID" --socket "$AGTERM_SOCKET"
```

Only the ticket ID enters worker identifiers and the fixed Russian Codex prompt. Ticket descriptions and
comments are never read; titles are sent only to the local picker.

## Limits

The picker is one flat native list because the public `agtermctl pick` contract has no tabs or Tab event.
This recipe does not change or rebuild AgTerm and does not provide its own TUI.

After selection, the first run may create the `Backlog` bucket. Creating a new worker also adds a branch
and worktree, claims the ticket, and opens a Session. Partial failures preserve completed steps for the
next retry.
For an untracked tracker config, it also appends `/.veans.yml` to the shared Git `info/exclude` and
copies the file into the worker. The recipe never removes worktrees, deletes branches, reverses claims,
closes Sessions, stashes, fetches, pulls, rebases, prunes stale metadata, or automatically removes a
stale lock.

The bucket request reads one page of up to 1000 items and refuses an incomplete response. Unknown or
contradictory combinations are safe stops; they require manual inspection.
