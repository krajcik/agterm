# Session position shortcuts

Select the first nine sessions with Cmd+1…Cmd+9 without modifying or rebuilding agterm.

## What it does

The installer adds nine ordinary custom commands to `keymap.conf`. Each command runs a small script that
reads the frontmost window's live tree, derives the same navigable order, and selects that session by its
full id. Tree mode follows workspace/session order, an applied workspace filter keeps only marked
workspaces, and flagged mode keeps only flagged sessions. Collapsed workspaces and a hidden sidebar do not
change the result.

The commands also appear in agterm's Custom Commands palette. An unavailable position is a quiet no-op.

## Requirements

- agterm 0.22.0 or later, which exposes the required tree fields and supplies custom commands with a
  PATH containing Homebrew and agterm's bundled CLI.
- A POSIX shell and `jq`.

Set `AGTERMCTL` if the executable is not `agtermctl` on `PATH`.

## Setup

With agterm running, run the installer from this directory, then reload the keymap:

```sh
./install.sh
agtermctl keymap reload
```

It copies the runtime script to `~/bin/agt-session-position`, asks agterm for its active `keymap.conf`,
and atomically replaces one marked Cmd+1…Cmd+9 block there. Re-running it repairs a partial block without
duplicating it. Existing keymap entries are preserved; agterm reports its normal collision diagnostic if
one already owns a chord.

Run the isolated smoke check after installation or local edits:

```sh
./smoke.sh
```

## Usage

Press Cmd+1 through Cmd+9 in an agterm window. The shortcut selects that one-based position in the current
navigable set. The same script can be called directly:

```sh
agt-session-position 3
```

## How it works

The script reads `tree --json` for `$AGT_WINDOW_ID` and keeps its existing order. In flagged mode it
flattens only sessions with `flagged: true`; in tree mode with `workspaceFilter: true` it flattens only
workspaces with `focused: true`; otherwise it flattens every workspace. It then calls `session select`
with the chosen session's full id, the same window id, and `$AGT_SOCKET` when present.

No session names are changed, and no state is stored between invocations.

## Limits

This is not native positional navigation. A session can move or close between the tree read and the
selection call; the script may then select the session that occupied the requested position just before
the change, or fail because that id closed.

The recipe does not add sidebar numbers, Settings controls, or a native Navigate submenu. Its commands
live in the Custom Commands palette. The installer overwrites only `~/bin/agt-session-position` and its
marked keymap block; it never removes either. Uninstall by deleting that file and the block between
`# session-position-shortcuts` and `# /session-position-shortcuts`.
