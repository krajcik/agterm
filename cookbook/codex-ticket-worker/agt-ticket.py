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

USAGE = "usage: agt-ticket start [ID]"
TASK_ID = re.compile(r"(?:#?[1-9][0-9]*|[A-Za-z][A-Za-z0-9_-]*-[1-9][0-9]*)\Z")
PROMPT = (
    "Реализуй тикет Vikunja {ticket}. Прочитай инструкции репозитория и выполни `veans prime`, "
    "затем загрузи только {ticket}. Работай только в этом worktree и только над этим тикетом; ты "
    "его единственный исполнитель. Сделай минимальное корректное изменение и запусти релевантные "
    "проверки. Создай коммит с отдельной строкой `Refs: {ticket}`. Оставь один HTML-комментарий с "
    "доказательствами: только реально выполненные команды и их результаты, включая ошибки. Если "
    "есть изменения для ревью, перемести только {ticket} в In Review и остановись. Если изменения "
    "не нужны, объясни причину в тикете, оставь его In Progress и остановись. Не выполняй merge, "
    "close, reopen, rebase, очистку worktree и не изменяй другие тикеты."
)


class SafeStop(Exception):
    """An expected operational stop whose message is safe to print."""


def run(
    argv: list[str], cwd: Path | None = None, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(argv, cwd=cwd, input=stdin, capture_output=True, text=True, check=False)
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


def section_value(text: str, section: str, key: str) -> int:
    lines = text.splitlines()
    headers = [index for index, line in enumerate(lines) if line == f"{section}:"]
    if len(headers) != 1:
        raise SafeStop(f".veans.yml must contain exactly one root {section} section")
    values = []
    for line in lines[headers[0] + 1 :]:
        if line and not line[0].isspace():
            break
        match = re.fullmatch(rf"[ \t]+{re.escape(key)}:[ \t]*([1-9][0-9]*)[ \t]*", line)
        if match:
            values.append(int(match.group(1)))
    if len(values) != 1:
        raise SafeStop(f".veans.yml must contain exactly one positive integer {section}.{key}")
    return values[0]


def parse_config(root: Path) -> tuple[int, int, int]:
    path = root / ".veans.yml"
    try:
        text = path.read_text()
    except OSError:
        raise SafeStop(f"tracker config is unavailable: {path}") from None
    return (
        config_value(text, "project_id"),
        config_value(text, "view_id"),
        section_value(text, "buckets", "todo"),
    )


def ignore_local_tracker_config(common: Path) -> None:
    exclude = common / "info" / "exclude"
    try:
        text = exclude.read_text() if exclude.exists() else ""
        if "/.veans.yml" not in text.splitlines():
            with exclude.open("a") as stream:
                if text and not text.endswith("\n"):
                    stream.write("\n")
                stream.write("/.veans.yml\n")
    except OSError:
        raise SafeStop(f"could not exclude local tracker config: {exclude}") from None


def copy_local_tracker_config(root: Path, worker: Path) -> None:
    target = worker / ".veans.yml"
    if target.exists():
        return
    try:
        shutil.copy2(root / ".veans.yml", target)
    except OSError:
        raise SafeStop(f"could not copy tracker config into worker: {target}") from None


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


def inspection_hint(context: dict[str, str]) -> str:
    ticket = context.get("ticket")
    branch = context.get("branch")
    worktree = context.get("worktree")
    if not ticket or not branch or not worktree:
        return ""
    return (
        f"; inspect with `veans show {shlex.quote(ticket)}`, "
        f"`git branch --list {shlex.quote(branch)}`, `git worktree list --porcelain`, "
        f"`ls -ld {shlex.quote(worktree)}`, and "
        "`agtermctl tree --json --window \"$AGTERM_WINDOW_ID\" --socket \"$AGTERM_SOCKET\"`"
    )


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


def find_source_buckets(
    veans: str,
    root: Path,
    project_id: int,
    view_id: int,
    todo_id: int,
    create_backlog: bool,
) -> dict[int, str]:
    path = f"/projects/{project_id}/views/{view_id}/buckets"

    def lookup() -> list[Any]:
        payload = json_output(
            [
                veans,
                "api",
                "GET",
                path,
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
        return items

    def backlogs(items: list[Any]) -> list[dict[str, Any]]:
        return [
            item
            for item in items
            if isinstance(item, dict)
            and item.get("title") == "Backlog"
            and item.get("project_view_id") == view_id
            and type(item.get("id")) is int
            and item["id"] > 0
        ]

    items = lookup()
    matches = backlogs(items)
    if not matches and create_backlog:
        json_output(
            [veans, "api", "POST", path, "--data", json.dumps({"title": "Backlog"})],
            root,
            "Backlog bucket creation",
        )
        items = lookup()
        matches = backlogs(items)
    if len(matches) > 1:
        raise SafeStop("configured view contains multiple Backlog buckets")
    if create_backlog and not matches:
        raise SafeStop("configured view is missing Backlog after creation")
    todo = [
        item
        for item in items
        if isinstance(item, dict)
        and item.get("id") == todo_id
        and item.get("project_view_id") == view_id
        and isinstance(item.get("title"), str)
        and item["title"]
    ]
    if len(todo) != 1:
        raise SafeStop("configured Todo bucket is missing from the configured view")
    if matches and matches[0]["id"] == todo_id:
        raise SafeStop("Backlog and Todo must be different buckets")
    sources = {todo_id: todo[0]["title"]}
    if matches:
        sources = {matches[0]["id"]: "Backlog", **sources}
    return sources


def source_bucket_title(task: Any, view_id: int, sources: dict[int, str]) -> str | None:
    buckets = task.get("buckets") if isinstance(task, dict) else None
    if not isinstance(buckets, list):
        return None
    matches = [
        bucket
        for bucket in buckets
        if isinstance(bucket, dict)
        and bucket.get("project_view_id") == view_id
    ]
    if len(matches) != 1 or matches[0].get("id") not in sources:
        return None
    bucket_id = matches[0]["id"]
    return sources[bucket_id]


def validate_identity(task: Any, project_id: int, index: int) -> None:
    if not isinstance(task, dict):
        raise SafeStop("ticket lookup must return an object")
    if task.get("project_id") != project_id or task.get("index") != index:
        raise SafeStop("ticket does not match the configured project and requested index")


def current_bucket(task: dict[str, Any], view_id: int) -> tuple[int, str]:
    buckets = task.get("buckets")
    if not isinstance(buckets, list):
        raise SafeStop("ticket buckets must be an array")
    matches = [
        bucket
        for bucket in buckets
        if isinstance(bucket, dict)
        and bucket.get("project_view_id") == view_id
        and type(bucket.get("id")) is int
        and bucket["id"] > 0
        and isinstance(bucket.get("title"), str)
        and bucket["title"]
    ]
    if len(matches) != 1:
        raise SafeStop("ticket must belong to exactly one bucket in the configured view")
    return matches[0]["id"], matches[0]["title"]


def task_state(task: dict[str, Any], view_id: int, sources: dict[int, str]) -> str:
    bucket_id, bucket_title = current_bucket(task, view_id)
    done = task.get("done")
    if bucket_id in sources:
        if done is not False:
            raise SafeStop("source ticket has a contradictory done flag")
        return sources[bucket_id].lower()
    if bucket_title == "Done":
        if done is not True:
            raise SafeStop("Done ticket has a contradictory done flag")
        return "done"
    if bucket_title == "Scrapped":
        if done is not True:
            raise SafeStop("Scrapped ticket has a contradictory done flag")
        return "scrapped"
    if done is not False:
        raise SafeStop("ticket is completed outside the configured Done or Scrapped bucket")
    if bucket_title in {"In Progress", "Doing"}:
        return "in-progress"
    if bucket_title == "In Review":
        return "in-review"
    raise SafeStop("ticket is in an unsupported bucket")


def pick_ticket(
    veans: str,
    agtermctl: str,
    root: Path,
    project_id: int,
    view_id: int,
    sources: dict[int, str],
) -> str:
    tasks = json_output([veans, "list"], root, "ticket list")
    if not isinstance(tasks, list):
        raise SafeStop("ticket list must return an array")
    candidates = []
    for task in tasks:
        bucket_title = source_bucket_title(task, view_id, sources)
        index = task.get("index") if isinstance(task, dict) else None
        title = task.get("title") if isinstance(task, dict) else None
        if (
            isinstance(task, dict)
            and task.get("project_id") == project_id
            and task.get("done") is False
            and type(index) is int
            and index > 0
            and isinstance(title, str)
            and bucket_title is not None
        ):
            identifier = task.get("identifier")
            display_id = identifier if isinstance(identifier, str) and TASK_ID.fullmatch(identifier) else f"#{index}"
            candidates.append(
                (
                    bucket_title != "Backlog",
                    -index,
                    {
                        "id": display_id,
                        "label": f"{display_id}  {title}",
                        "subtitle": (
                            f"{bucket_title} · may create Backlog · claim → In Progress · "
                            "add branch label · Codex may comment and move to In Review"
                        ),
                    },
                )
            )
    if not candidates:
        raise SafeStop("Backlog and Todo contain no open tickets")
    rows = [row for _, _, row in sorted(candidates, key=lambda candidate: candidate[:2])]
    result = run(
        [
            agtermctl,
            "pick",
            "--prompt",
            "Start ticket — selection approves Vikunja changes",
            "--window",
            os.environ["AGTERM_WINDOW_ID"],
            "--socket",
            os.environ["AGTERM_SOCKET"],
        ],
        root,
        json.dumps(rows),
    )
    if result.returncode == 2:
        raise SafeStop("ticket picker was cancelled")
    if result.returncode != 0:
        raise SafeStop(f"ticket picker failed (exit {result.returncode})")
    try:
        choice = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise SafeStop("ticket picker returned invalid JSON") from None
    selected = choice.get("id") if isinstance(choice, dict) and choice.get("result") == "picked" else None
    if selected not in {row["id"] for row in rows}:
        raise SafeStop("ticket picker returned an unknown ticket")
    return selected


def branch_labels(task: dict[str, Any]) -> list[str]:
    labels = task.get("labels")
    if not isinstance(labels, list):
        return []
    return [
        title
        for label in labels
        if isinstance(label, dict)
        and isinstance((title := label.get("title")), str)
        and title.startswith("veans:branch:")
    ]


def ensure_branch_label(
    veans: str, root: Path, display_id: str, task: Any, branch: str
) -> dict[str, Any]:
    if not isinstance(task, dict):
        raise SafeStop("claim must return a ticket object")
    if branch_labels(task):
        return task
    updated = json_output(
        [veans, "update", display_id, "--label-add", f"branch:{branch}"],
        root,
        "branch label update",
    )
    if not isinstance(updated, dict):
        raise SafeStop("branch label update must return a ticket object")
    return updated


def verify_claim(
    claim: Any,
    project_id: int,
    view_id: int,
    index: int,
    branch: str,
) -> None:
    validate_identity(claim, project_id, index)
    if claim.get("done") is not False or current_bucket(claim, view_id)[1] not in {
        "In Progress",
        "Doing",
    }:
        raise SafeStop("claim did not move the ticket to In Progress")
    if branch_labels(claim) != [f"veans:branch:{branch}"]:
        raise SafeStop("claim did not return the single canonical branch label")


def session_nodes(tree: Any) -> list[dict[str, Any]]:
    try:
        workspaces = tree["result"]["tree"]["workspaces"]
    except (KeyError, TypeError):
        raise SafeStop("agterm tree returned an invalid session tree") from None
    if not isinstance(workspaces, list):
        raise SafeStop("agterm tree workspaces must be an array")
    nodes = []
    for workspace in workspaces:
        for session_node in workspace.get("sessions", []) if isinstance(workspace, dict) else []:
            if isinstance(session_node, dict):
                nodes.append(session_node)
    return nodes


def find_session(tree: Any, session_id: str) -> dict[str, Any] | None:
    return next((node for node in session_nodes(tree) if node.get("id") == session_id), None)


def is_codex(argv: Any, codex: str) -> bool:
    if not isinstance(argv, list) or not all(isinstance(part, str) for part in argv) or not argv:
        return False
    codex_real = os.path.realpath(codex)
    if os.path.realpath(argv[0]) == codex_real:
        return True
    return Path(argv[0]).name in {"node", "nodejs"} and any(
        os.path.realpath(part) == codex_real for part in argv[1:3]
    )


def process_name(argv: Any) -> str:
    return Path(argv[0]).name if isinstance(argv, list) and argv and isinstance(argv[0], str) else "unknown"


def same_path(left: str | Path, right: str | Path) -> bool:
    return os.path.realpath(os.path.abspath(left)) == os.path.realpath(os.path.abspath(right))


def inspect_worker(
    git: str, root: Path, branch: str, path: Path, entries: list[dict[str, str]]
) -> tuple[bool, dict[str, str] | None]:
    branch_check = run([git, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], root)
    if branch_check.returncode not in (0, 1):
        raise SafeStop(f"could not inspect branch {branch}")
    branch_ref = f"refs/heads/{branch}"
    by_branch = [entry for entry in entries if entry.get("branch") == branch_ref]
    by_path = [entry for entry in entries if same_path(entry.get("worktree", ""), path)]
    if len(by_branch) > 1 or len(by_path) > 1:
        raise SafeStop("canonical branch or worktree has multiple Git registrations")
    if by_branch and by_path and by_branch[0] is not by_path[0]:
        raise SafeStop("canonical branch and path point to different Git worktrees")
    registration = (by_branch or by_path or [None])[0]
    if registration:
        if registration.get("branch") != branch_ref or not same_path(registration["worktree"], path):
            raise SafeStop("canonical branch is registered at another path or path uses another branch")
        if "prunable" in registration or not path.is_dir():
            raise SafeStop("canonical worktree registration is stale")
    elif os.path.lexists(path):
        raise SafeStop(f"canonical path is occupied but unregistered: {shlex.quote(str(path))}")
    branch_exists = branch_check.returncode == 0
    if registration and not branch_exists:
        raise SafeStop("canonical worktree exists but its branch is missing")
    return branch_exists, registration


def select_session(agtermctl: str, root: Path, session_id: str) -> None:
    output(
        [
            agtermctl,
            "session",
            "select",
            "--target",
            session_id,
            "--window",
            os.environ["AGTERM_WINDOW_ID"],
            "--socket",
            os.environ["AGTERM_SOCKET"],
        ],
        root,
        "session selection",
    )


def reconcile_session(
    agtermctl: str,
    codex: str,
    root: Path,
    session_name: str,
    worker_path: Path,
    display_id: str,
    context: dict[str, str],
) -> tuple[str, str]:
    window = os.environ["AGTERM_WINDOW_ID"]
    socket = os.environ["AGTERM_SOCKET"]
    tree_args = [agtermctl, "tree", "--json", "--window", window, "--socket", socket]
    tree = json_output(tree_args, root, "session lookup")
    matches = [
        node
        for node in session_nodes(tree)
        if isinstance(node.get("cwd"), str) and same_path(node["cwd"], worker_path)
    ]
    if len(matches) > 1:
        details = ", ".join(
            f"{node.get('id', '?')}:{node.get('name', '?')}:{process_name(node.get('foreground'))}"
            for node in matches
        )
        raise SafeStop(f"multiple sessions use the canonical worktree: {details}")
    if matches:
        node = matches[0]
        session_id = node.get("id")
        if not isinstance(session_id, str) or not session_id:
            raise SafeStop("matching session has no valid id")
        context["session"] = session_id
        select_session(agtermctl, root, session_id)
        if node.get("realized") is True and is_codex(node.get("foreground"), codex):
            context["stage"] = "confirmed"
            return "resumed", session_id
        raise SafeStop(
            "canonical worktree is occupied by a non-Codex session "
            f"{session_id} name={json.dumps(node.get('name'))} "
            f"foreground={process_name(node.get('foreground'))}"
        )

    prompt = PROMPT.format(ticket=display_id)
    codex_argv = [codex]
    if Path(codex).suffix == ".js":
        codex_argv.insert(0, executable("node"))
    codex_command = shlex.join([*codex_argv, "-C", str(worker_path)])
    session_command = shlex.join(["/bin/zsh", "-lc", f"exec {codex_command}"])
    session_result = json_output(
        [
            agtermctl,
            "session",
            "new",
            "--json",
            "--cwd",
            str(worker_path),
            "--name",
            session_name,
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
    time.sleep(2.0)
    node = find_session(json_output(tree_args, root, "session verification"), session_id)
    if (
        not node
        or not isinstance(node.get("cwd"), str)
        or not same_path(node["cwd"], worker_path)
        or node.get("realized") is not True
        or not is_codex(node.get("foreground"), codex)
    ):
        raise SafeStop("created session is not realized with Codex in the foreground")
    output(
        [
            agtermctl,
            "session",
            "type",
            prompt,
            "--target",
            session_id,
            "--window",
            window,
            "--socket",
            socket,
        ],
        root,
        "prompt typing",
    )
    context["stage"] = "confirmed"
    return "started", session_id


def start(raw_id: str | None, context: dict[str, str]) -> int:
    context["stage"] = "preflight"
    git = executable("git")
    root_text = output([git, "rev-parse", "--show-toplevel"], Path.cwd(), "git repository lookup")
    root = Path(root_text)
    project_id, view_id, todo_id = parse_config(root)
    tracker_config_tracked = bool(
        output([git, "ls-files", "--", ".veans.yml"], root, "tracker config lookup")
    )
    if tracker_config_tracked and output(
        [git, "status", "--porcelain", "--", ".veans.yml"],
        root,
        "tracker config status lookup",
    ):
        raise SafeStop("tracked .veans.yml must match HEAD when starting a worker")
    veans = executable("veans")
    agtermctl = executable("agtermctl", os.environ.get("AGTERMCTL", ""))
    codex = executable("codex")

    required_environment = ("AGTERM_SESSION_ID", "AGTERM_WINDOW_ID", "AGTERM_SOCKET")
    if os.environ.get("AGTERM_ENABLED") != "1" or any(
        not os.environ.get(key) for key in required_environment
    ):
        raise SafeStop("run inside an agterm session with its session, window, and socket identifiers")
    sources = find_source_buckets(
        veans, root, project_id, view_id, todo_id, create_backlog=raw_id is not None
    )
    if raw_id is None:
        raw_id = pick_ticket(veans, agtermctl, root, project_id, view_id, sources)
        if "Backlog" not in sources.values():
            sources = find_source_buckets(
                veans, root, project_id, view_id, todo_id, create_backlog=True
            )
    ticket_arg, requested_index = normalize_task_id(raw_id)
    context["ticket"] = ticket_arg
    display_id = ticket_arg

    entries = worktrees(git, root)
    main_worktree = Path(entries[0]["worktree"])
    project = re.sub(r"[^\w-]+", "-", main_worktree.name.lower()).strip("-_")
    if not project:
        raise SafeStop("main worktree name has no filesystem-safe characters")
    worker = f"{project}-{requested_index}"
    branch = f"agt/{worker}"
    worker_path = main_worktree.parent / f"{main_worktree.name}-worktrees" / worker
    common = Path(output(
        [git, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        root,
        "git common directory lookup",
    ))
    local_tracker_config = not tracker_config_tracked
    context.update(worker=worker, branch=branch, worktree=str(worker_path))

    with WorkerLock(common / "agt-ticket-locks" / worker):
        context["stage"] = "locked"
        task = json_output([veans, "show", display_id], root, "ticket lookup")
        validate_identity(task, project_id, requested_index)
        status = task_state(task, view_id, sources)
        context["status"] = status
        if status == "in-review":
            raise SafeStop("ticket is already In Review; inspect its canonical branch and worktree")
        if status in {"done", "scrapped"}:
            raise SafeStop(f"ticket is already {status}")
        if local_tracker_config:
            ignore_local_tracker_config(common)

        entries = worktrees(git, root)
        branch_exists, registration = inspect_worker(git, root, branch, worker_path, entries)
        if status in {name.lower() for name in sources.values()}:
            if branch_labels(task):
                raise SafeStop("unclaimed ticket already has a branch label")
            if registration:
                pass
            elif branch_exists:
                raise SafeStop("canonical branch exists without a confirmed worktree or claim")
            else:
                branch_now = output([git, "branch", "--show-current"], root, "current branch lookup")
                if not branch_now:
                    raise SafeStop("caller must be on a named branch when creating a worker")
                caller_head = output([git, "rev-parse", "HEAD"], root, "caller HEAD lookup")
                worker_path.parent.mkdir(parents=True, exist_ok=True)
                created = run(
                    [git, "worktree", "add", "-b", branch, str(worker_path), caller_head], root
                )
                if created.returncode != 0:
                    raise SafeStop(f"git worktree add failed (exit {created.returncode})")
                context["stage"] = "worktree-created"
            if local_tracker_config:
                copy_local_tracker_config(root, worker_path)
            claim = json_output([veans, "claim", display_id], worker_path, "ticket claim")
            claim = ensure_branch_label(veans, worker_path, display_id, claim, branch)
            verify_claim(claim, project_id, view_id, requested_index, branch)
            context.update(stage="claimed", status="in-progress")
        elif status == "in-progress":
            if not branch_exists:
                raise SafeStop("canonical branch from the ticket label does not exist")
            if not branch_labels(task) and registration:
                task = ensure_branch_label(veans, worker_path, display_id, task, branch)
                verify_claim(task, project_id, view_id, requested_index, branch)
            if branch_labels(task) != [f"veans:branch:{branch}"]:
                raise SafeStop("In Progress ticket lacks the single canonical branch label")
            if not registration:
                worker_path.parent.mkdir(parents=True, exist_ok=True)
                restored = run([git, "worktree", "add", str(worker_path), branch], root)
                if restored.returncode != 0:
                    raise SafeStop(f"git worktree restore failed (exit {restored.returncode})")
                context["stage"] = "worktree-restored"
            if local_tracker_config:
                copy_local_tracker_config(root, worker_path)
        else:
            raise SafeStop(f"ticket status is not startable: {status}")

        action, session_id = reconcile_session(
            agtermctl,
            codex,
            root,
            f"{project} #{requested_index}",
            worker_path,
            display_id,
            context,
        )

    print(
        f"agt-ticket: {action} "
        f"ticket={display_id} worker={worker} branch={branch} worktree={worker_path} session={session_id}"
    )
    return 0


def main(argv: list[str]) -> int:
    if (
        len(argv) not in (1, 2)
        or argv[0] != "start"
        or (len(argv) == 2 and not TASK_ID.fullmatch(argv[1]))
    ):
        print(USAGE, file=sys.stderr)
        return 2
    context: dict[str, str] = {}
    try:
        return start(argv[1] if len(argv) == 2 else None, context)
    except SafeStop as error:
        print(f"agt-ticket: {error}{inspection_hint(context)}{diagnostics(context)}", file=sys.stderr)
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
