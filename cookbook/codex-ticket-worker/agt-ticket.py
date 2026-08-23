#!/usr/bin/env python3
"""Start one Vikunja ticket in an isolated Codex worktree and agterm session."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import TracebackType
from typing import Any

USAGE = "usage: agt-ticket start ID"
TASK_ID = re.compile(r"(?:#?[1-9][0-9]*|[A-Za-z][A-Za-z0-9_-]*-[1-9][0-9]*)\Z")
PROMPT = """Implement Vikunja ticket {ticket}.

Read the repository instructions and `veans prime`, then load only {ticket}. Work only in this
worktree and only on that ticket; you are its sole writer. Make the smallest correct change and run
the relevant checks. Commit with a separate `Refs: {ticket}` line. Post one HTML evidence comment
listing only commands actually run and their results, including failures. If there are reviewable
changes, move only {ticket} to In Review and stop. If no change is needed, explain why in the ticket,
leave it In Progress, and stop. Do not merge, close, reopen, rebase, clean up worktrees, or modify any
other ticket."""


class SafeStop(Exception):
    """An expected operational stop whose message is safe to print."""


def run(argv: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)
    except OSError:
        raise SafeStop(f"could not start {Path(argv[0]).name}") from None


def output(argv: list[str], cwd: Path, label: str) -> str:
    result = run(argv, cwd)
    if result.returncode != 0:
        raise SafeStop(f"{label} failed (exit {result.returncode})")
    return result.stdout.strip()


def json_output(argv: list[str], cwd: Path, label: str) -> Any:
    raw = output(argv, cwd, label)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise SafeStop(f"{label} returned invalid JSON") from None


def executable(name: str, override: str = "") -> str:
    found = shutil.which(override or name)
    if not found:
        raise SafeStop(f"required command is unavailable: {name}")
    return str(Path(found).resolve())


def config_value(text: str, key: str) -> int:
    prefix = f"{key}:"
    lines = [line for line in text.splitlines() if line.startswith(prefix)]
    if len(lines) != 1:
        raise SafeStop(f".veans.yml must contain exactly one root {key}")
    match = re.fullmatch(rf"{re.escape(prefix)}[ \t]*([1-9][0-9]*)[ \t]*", lines[0])
    if not match:
        raise SafeStop(f".veans.yml root {key} must be a positive unquoted integer")
    return int(match.group(1))


def parse_config(root: Path) -> tuple[int, int]:
    path = root / ".veans.yml"
    try:
        text = path.read_text()
    except OSError:
        raise SafeStop(f"tracker config is unavailable: {path}") from None
    return config_value(text, "project_id"), config_value(text, "view_id")


def normalize_task_id(value: str) -> tuple[str, int]:
    if value.startswith("#") or value.isdigit():
        index = int(value.removeprefix("#"))
        return f"#{index}", index
    return value, int(value.rsplit("-", 1)[1])


def worktrees(git: str, root: Path) -> list[dict[str, str]]:
    raw = output([git, "worktree", "list", "--porcelain"], root, "git worktree list")
    entries = []
    for block in raw.split("\n\n"):
        entry = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            entry[key] = value
        if entry.get("worktree"):
            entries.append(entry)
    if not entries:
        raise SafeStop("git reported no main worktree")
    return entries


def diagnostics(context: dict[str, str]) -> str:
    keys = ("stage", "ticket", "worker", "branch", "worktree", "status", "session")
    values = [f"{key}={context[key]}" for key in keys if context.get(key)]
    return f"; {' '.join(values)}" if values else ""


class WorkerLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.owner = path / "owner.json"
        self.handlers: dict[int, Any] = {}
        self.held = False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.path.mkdir()
        except FileExistsError:
            raise SafeStop(f"worker lock exists: {self.path}; inspect its owner.json") from None
        try:
            self.owner.write_text(json.dumps({"pid": os.getpid(), "started": int(time.time())}) + "\n")
        except OSError:
            self.path.rmdir()
            raise SafeStop(f"could not record worker lock owner: {self.path}") from None
        self.held = True
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self.handlers[signum] = signal.getsignal(signum)
            signal.signal(signum, self._signal)
        return self

    @staticmethod
    def _signal(signum: int, _frame: Any) -> None:
        raise SystemExit(128 + signum)

    def __exit__(
        self,
        _kind: type[BaseException] | None,
        _value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        for signum, handler in self.handlers.items():
            signal.signal(signum, handler)
        if self.held:
            try:
                self.owner.unlink()
                self.path.rmdir()
                self.path.parent.rmdir()
            except OSError:
                pass
            self.held = False


def find_backlog(veans: str, root: Path, project_id: int, view_id: int) -> int:
    payload = json_output(
        [
            veans,
            "api",
            "GET",
            f"/projects/{project_id}/views/{view_id}/buckets",
            "--query",
            "page=1",
            "--query",
            "per_page=1000",
        ],
        root,
        "bucket lookup",
    )
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise SafeStop("bucket lookup must return an object with an items array")
    items = payload["items"]
    if type(payload.get("total")) is not int or payload["total"] != len(items):
        raise SafeStop("bucket lookup is incomplete")
    matches = [
        item
        for item in items
        if isinstance(item, dict)
        and item.get("title") == "Backlog"
        and item.get("project_view_id") == view_id
        and type(item.get("id")) is int
        and item["id"] > 0
    ]
    if len(matches) != 1:
        raise SafeStop("configured view must contain exactly one Backlog bucket")
    return matches[0]["id"]


def validate_task(task: Any, project_id: int, view_id: int, index: int, backlog_id: int) -> None:
    if not isinstance(task, dict):
        raise SafeStop("ticket lookup must return an object")
    if task.get("project_id") != project_id or task.get("index") != index:
        raise SafeStop("ticket does not match the configured project and requested index")
    buckets = task.get("buckets")
    in_backlog = isinstance(buckets, list) and any(
        isinstance(bucket, dict)
        and bucket.get("id") == backlog_id
        and bucket.get("project_view_id") == view_id
        for bucket in buckets
    )
    if task.get("done") is not False or not in_backlog:
        raise SafeStop("ticket is not an open task in the configured Backlog bucket")


def verify_claim(claim: Any, project_id: int, index: int) -> None:
    if not isinstance(claim, dict) or claim.get("project_id") != project_id or claim.get("index") != index:
        raise SafeStop("claim returned a ticket other than the requested one")
    if claim.get("done") is not False:
        raise SafeStop("claim returned a completed ticket")


def find_session(tree: Any, session_id: str) -> dict[str, Any] | None:
    try:
        workspaces = tree["result"]["tree"]["workspaces"]
    except (KeyError, TypeError):
        return None
    for workspace in workspaces if isinstance(workspaces, list) else []:
        for session_node in workspace.get("sessions", []) if isinstance(workspace, dict) else []:
            if isinstance(session_node, dict) and session_node.get("id") == session_id:
                return session_node
    return None


def is_codex(argv: Any, codex: str) -> bool:
    if not isinstance(argv, list) or not all(isinstance(part, str) for part in argv) or not argv:
        return False
    codex_real = os.path.realpath(codex)
    if os.path.realpath(argv[0]) == codex_real:
        return True
    return Path(argv[0]).name in {"node", "nodejs"} and any(
        os.path.realpath(part) == codex_real for part in argv[1:3]
    )


def guard_worker_state(git: str, root: Path, branch: str, path: Path, entries: list[dict[str, str]]) -> None:
    branch_check = run([git, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], root)
    if branch_check.returncode not in (0, 1):
        raise SafeStop(f"could not inspect branch {branch}")
    registered = any(
        entry.get("branch") == f"refs/heads/{branch}"
        or os.path.abspath(entry.get("worktree", "")) == os.path.abspath(path)
        for entry in entries
    )
    if branch_check.returncode == 0 or os.path.lexists(path) or registered:
        quoted = shlex.quote(str(path))
        raise SafeStop(
            f"worker state already exists; inspect with `git branch --list {shlex.quote(branch)}`, "
            f"`git worktree list --porcelain`, and `ls -ld {quoted}`"
        )


def start(raw_id: str, context: dict[str, str]) -> int:
    ticket_arg, requested_index = normalize_task_id(raw_id)
    context.update(stage="preflight", ticket=ticket_arg)

    git = executable("git")
    root_text = output([git, "rev-parse", "--show-toplevel"], Path.cwd(), "git repository lookup")
    root = Path(root_text)
    project_id, view_id = parse_config(root)
    veans = executable("veans")
    agtermctl = executable("agtermctl", os.environ.get("AGTERMCTL", ""))
    codex = executable("codex")

    required_environment = ("AGTERM_SESSION_ID", "AGTERM_WINDOW_ID", "AGTERM_SOCKET")
    if os.environ.get("AGTERM_ENABLED") != "1" or any(not os.environ.get(key) for key in required_environment):
        raise SafeStop("run inside an agterm session with its session, window, and socket identifiers")
    branch_now = output([git, "branch", "--show-current"], root, "current branch lookup")
    if not branch_now:
        raise SafeStop("caller must be on a named branch")
    if output([git, "status", "--porcelain"], root, "working tree lookup"):
        raise SafeStop("caller worktree must be clean, including untracked files")

    backlog_id = find_backlog(veans, root, project_id, view_id)
    task = json_output([veans, "show", ticket_arg], root, "ticket lookup")
    validate_task(task, project_id, view_id, requested_index, backlog_id)
    display_id = ticket_arg
    context["ticket"] = display_id

    worker = f"p{project_id}-{requested_index}"
    branch = f"agt/{worker}"
    entries = worktrees(git, root)
    main_worktree = Path(entries[0]["worktree"])
    worker_path = main_worktree.parent / f"{main_worktree.name}-worktrees" / worker
    common = Path(output(
        [git, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        root,
        "git common directory lookup",
    ))
    context.update(worker=worker, branch=branch, worktree=str(worker_path), status="backlog")

    with WorkerLock(common / "agt-ticket-locks" / worker):
        context["stage"] = "locked"
        guard_worker_state(git, root, branch, worker_path, entries)
        caller_head = output([git, "rev-parse", "HEAD"], root, "caller HEAD lookup")
        worker_path.parent.mkdir(parents=True, exist_ok=True)
        created = run([git, "worktree", "add", "-b", branch, str(worker_path), caller_head], root)
        if created.returncode != 0:
            raise SafeStop(f"git worktree add failed (exit {created.returncode})")
        context["stage"] = "worktree-created"

        claim = json_output([veans, "claim", display_id], worker_path, "ticket claim")
        verify_claim(claim, project_id, requested_index)
        context.update(stage="claimed", status="in-progress")

        prompt = PROMPT.format(ticket=display_id)
        session_command = shlex.join([codex, "-C", str(worker_path), prompt])
        socket = os.environ["AGTERM_SOCKET"]
        window = os.environ["AGTERM_WINDOW_ID"]
        session_result = json_output(
            [
                agtermctl,
                "session",
                "new",
                "--cwd",
                str(worker_path),
                "--name",
                worker,
                "--command",
                session_command,
                "--after",
                os.environ["AGTERM_SESSION_ID"],
                "--window",
                window,
                "--socket",
                socket,
            ],
            root,
            "session creation",
        )
        try:
            session_id = session_result["result"]["id"]
        except (KeyError, TypeError):
            raise SafeStop("session creation returned no session id") from None
        if not isinstance(session_id, str) or not session_id:
            raise SafeStop("session creation returned an invalid session id")
        context.update(stage="session-created", session=session_id)

        time.sleep(0.25)
        tree = json_output(
            [agtermctl, "tree", "--json", "--window", window, "--socket", socket],
            root,
            "session verification",
        )
        node = find_session(tree, session_id)
        if not node or node.get("realized") is not True or not is_codex(node.get("foreground"), codex):
            raise SafeStop("created session is not realized with Codex in the foreground")
        context["stage"] = "confirmed"

    print(
        "agt-ticket: started "
        f"ticket={display_id} worker={worker} branch={branch} worktree={worker_path} session={session_id}"
    )
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "start" or not TASK_ID.fullmatch(argv[1]):
        print(USAGE, file=sys.stderr)
        return 2
    context: dict[str, str] = {}
    try:
        return start(argv[1], context)
    except SafeStop as error:
        print(f"agt-ticket: {error}{diagnostics(context)}", file=sys.stderr)
        return 1
    except SystemExit:
        print(f"agt-ticket: interrupted{diagnostics(context)}", file=sys.stderr)
        raise
    except OSError as error:
        location = f" at {error.filename}" if error.filename else ""
        print(f"agt-ticket: filesystem operation failed{location}{diagnostics(context)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
