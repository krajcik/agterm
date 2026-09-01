#!/usr/bin/env python3
"""Public CLI smoke check for the codex-ticket-worker recipe."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

CLI = Path(__file__).with_name("agt-ticket.py")
USAGE = "usage: agt-ticket start [ID]"
SHIM = r'''#!__PYTHON__
import json
import os
import shlex
import signal
import sys
import time
from pathlib import Path

name = Path(sys.argv[0]).name
args = sys.argv[1:]
scenario = os.environ.get("SMOKE_SCENARIO", "happy")
missing_backlog = scenario.startswith("missing_backlog")
log_path = Path(os.environ["SMOKE_LOG"])
tracker_path = Path(os.environ["SMOKE_TRACKER_STATE"])
bucket_path = Path(os.environ["SMOKE_BUCKET_STATE"])
stdin = sys.stdin.read() if name == "agtermctl" and args[:1] == ["pick"] else ""
with log_path.open("a") as stream:
    stream.write(json.dumps({"cmd": name, "args": args, "cwd": os.getcwd(), "stdin": stdin}) + "\n")

if name == "veans":
    if args[:2] == ["api", "GET"]:
        items = [
            {"id": 91, "title": "Backlog", "project_view_id": 24},
            {"id": 24, "title": "To-Do", "project_view_id": 24},
        ]
        if missing_backlog and not bucket_path.exists():
            items = items[1:]
        elif scenario == "duplicate_backlog":
            items.append({"id": 92, "title": "Backlog", "project_view_id": 24})
        elif scenario == "wrong_view":
            items[0]["project_view_id"] = 99
        total = len(items) + (1 if scenario == "incomplete_buckets" else 0)
        if scenario == "invalid_bucket_shape":
            print(json.dumps([]))
        else:
            print(json.dumps({"items": items, "total": total}))
    elif args[:2] == ["api", "POST"]:
        if (
            not missing_backlog
            or args[2:4] != ["/projects/6/views/24/buckets", "--data"]
            or json.loads(args[4]) != {"title": "Backlog"}
        ):
            print("unexpected bucket creation", file=sys.stderr)
            sys.exit(1)
        bucket_path.write_text("created\n")
        print(json.dumps({"id": 91, "title": "Backlog", "project_view_id": 24}))
    elif args[:1] == ["list"]:
        tasks = [
            {
                "project_id": 6,
                "index": 33,
                "done": False,
                "title": (
                    "Todo task"
                    if scenario in {"picker_todo", "missing_backlog_picker"}
                    else "Backlog task"
                ),
                "buckets": [{
                    "id": 24 if scenario in {"picker_todo", "missing_backlog_picker"} else 91,
                    "title": (
                        "To-Do"
                        if scenario in {"picker_todo", "missing_backlog_picker"}
                        else "Backlog"
                    ),
                    "project_view_id": 24,
                }],
            },
            {
                "project_id": 6,
                "index": 34,
                "done": False,
                "title": "Todo task",
                "buckets": [{"id": 24, "title": "To-Do", "project_view_id": 24}],
            },
            {
                "project_id": 6,
                "index": 35,
                "done": False,
                "title": "Already claimed",
                "buckets": [{"id": 25, "title": "In Progress", "project_view_id": 24}],
            },
            {
                "project_id": 6,
                "index": 36,
                "done": False,
                "title": "Ambiguous membership",
                "buckets": [
                    {"id": 91, "title": "Backlog", "project_view_id": 24},
                    {"id": 25, "title": "In Progress", "project_view_id": 24},
                ],
            },
            {
                "project_id": 6,
                "index": 37,
                "done": False,
                "title": "Fresh backlog task",
                "buckets": [{"id": 91, "title": "Backlog", "project_view_id": 24}],
            },
            {
                "project_id": 6,
                "index": 38,
                "done": False,
                "title": "Fresh todo task",
                "buckets": [{"id": 24, "title": "To-Do", "project_view_id": 24}],
            },
        ]
        print(json.dumps([] if scenario == "picker_empty" else tasks))
    elif args[:1] == ["show"]:
        identifier = "BAD\nINSTRUCTION" if scenario == "hostile_identifier" else (
            args[1] if "-" in args[1] else "#33"
        )
        task = {
            "project_id": 7 if scenario == "wrong_project" else 6,
            "index": 34 if scenario == "wrong_index" else 33,
            "identifier": identifier,
            "done": scenario in {"done_ticket", "scrapped_ticket"},
            "title": "must never enter argv",
            "description": "must never enter argv",
            "buckets": [{
                "id": (
                    92 if scenario == "outside_backlog"
                    else 24 if scenario in {"picker_todo", "missing_backlog_picker"}
                    else 27 if scenario == "in_review_ticket"
                    else 26 if scenario == "done_ticket"
                    else 28 if scenario == "scrapped_ticket"
                    else 91
                ),
                "title": (
                    "To-Do" if scenario in {"picker_todo", "missing_backlog_picker"}
                    else "In Review" if scenario == "in_review_ticket"
                    else "Done" if scenario == "done_ticket"
                    else "Scrapped" if scenario == "scrapped_ticket"
                    else "Backlog"
                ),
                "project_view_id": 24,
            }],
            "labels": [],
        }
        if tracker_path.exists() and scenario not in {"in_review_ticket", "done_ticket", "scrapped_ticket"}:
            task.update(json.loads(tracker_path.read_text()))
        print(json.dumps(task))
    elif args[:1] == ["claim"]:
        if scenario.startswith("signal_"):
            os.kill(os.getppid(), getattr(signal, scenario.removeprefix("signal_")))
            time.sleep(0.1)
            sys.exit(0)
        if scenario == "claim_fail":
            print("claim failed", file=sys.stderr)
            sys.exit(1)
        expected = Path(os.environ["SMOKE_WORKER"])
        if Path.cwd() != expected:
            print("claim ran outside worker", file=sys.stderr)
            sys.exit(1)
        if not (expected / ".veans.yml").is_file():
            print("worker tracker config is missing", file=sys.stderr)
            sys.exit(1)
        claimed = {
            "project_id": 6,
            "index": 33,
            "identifier": args[1],
            "done": False,
            "buckets": [{
                "id": 25,
                "title": "Doing" if scenario == "doing_without_branch_label" else "In Progress",
                "project_view_id": 24,
            }],
            "labels": (
                []
                if scenario == "doing_without_branch_label"
                else [{"title": f"veans:branch:{os.environ['SMOKE_BRANCH']}"}]
            ),
        }
        tracker_path.write_text(json.dumps(claimed))
        print(json.dumps(claimed))
    elif args[:1] == ["update"]:
        if (
            scenario != "doing_without_branch_label"
            or args[2:] != ["--label-add", f"branch:{os.environ['SMOKE_BRANCH']}"]
        ):
            print("unexpected veans update", file=sys.stderr)
            sys.exit(1)
        updated = json.loads(tracker_path.read_text())
        updated["labels"] = [{"title": f"veans:branch:{os.environ['SMOKE_BRANCH']}"}]
        tracker_path.write_text(json.dumps(updated))
        print(json.dumps(updated))
    else:
        print("unexpected veans call", file=sys.stderr)
        sys.exit(1)
elif name == "agtermctl":
    if args[:1] == ["pick"]:
        if scenario in {"picker_cancel", "missing_backlog_cancel"}:
            sys.exit(2)
        print(json.dumps({"result": "picked", "id": "#999" if scenario == "picker_unknown" else "#33"}))
    elif args[:2] == ["session", "new"]:
        if scenario == "session_fail":
            print("session failed", file=sys.stderr)
            sys.exit(1)
        def value(flag):
            return args[args.index(flag) + 1]
        state = {
            "id": "new-session",
            "cwd": value("--cwd"),
            "name": value("--name"),
            "command": value("--command"),
        }
        Path(os.environ["SMOKE_STATE"]).write_text(json.dumps(state))
        print(json.dumps({"result": {"id": state["id"]}}) if "--json" in args else state["id"])
    elif args[:2] == ["tree", "--json"]:
        state_path = Path(os.environ["SMOKE_STATE"])
        sessions = []
        if state_path.exists():
            state = json.loads(state_path.read_text())
            command = shlex.split(state["command"])
            if command[:2] == ["/bin/zsh", "-lc"]:
                command = shlex.split(command[2])
                if command[:1] == ["exec"]:
                    command = command[1:]
            foreground = command
            if scenario == "node_wrapper":
                foreground = ["/usr/local/bin/node", os.environ["SMOKE_CODEX"], *command[1:]]
            elif scenario == "non_codex_session":
                foreground = ["/bin/zsh"]
            sessions.append({
                "id": state["id"],
                "name": state["name"],
                "cwd": state["cwd"],
                "realized": scenario != "unrealized_session",
                "foreground": foreground,
            })
            if scenario == "multiple_sessions":
                sessions.append({**sessions[0], "id": "second-session", "name": "duplicate"})
        print(json.dumps({"result": {"tree": {"workspaces": [{"sessions": sessions}]}}}))
    elif args[:2] == ["session", "select"]:
        print(json.dumps({"result": {"id": args[args.index("--target") + 1]}}))
    elif args[:2] == ["session", "type"]:
        print(json.dumps({"result": {"id": args[args.index("--target") + 1]}}))
    else:
        print("unexpected agtermctl call", file=sys.stderr)
        sys.exit(1)
elif name == "codex":
    sys.exit(0)
else:
    print(f"unexpected shim name: {name}", file=sys.stderr)
    sys.exit(1)
'''


def command(*args: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=False)


def invoke(cwd: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return command(sys.executable, str(CLI), *args, cwd=cwd, env=env)


def expect_usage(*args: str) -> None:
    result = command(sys.executable, str(CLI), *args, cwd=CLI.parent)
    assert result.returncode == 2, (args, result)
    assert USAGE in result.stderr, (args, result.stderr)


def git(cwd: Path, *args: str) -> str:
    result = command("git", *args, cwd=cwd)
    assert result.returncode == 0, (args, result.stderr)
    return result.stdout.strip()


def write_shims(directory: Path) -> None:
    directory.mkdir()
    source = SHIM.replace("__PYTHON__", sys.executable)
    for name in ("veans", "agtermctl", "codex"):
        path = directory / name
        path.write_text(source)
        path.chmod(0o755)


@contextmanager
def smoke_case(
    scenario: str = "happy", project: str = "sample", project_slug: str | None = None
) -> Iterator[dict[str, Any]]:
    with tempfile.TemporaryDirectory(prefix="agt-ticket-smoke-") as temporary:
        root = Path(temporary).resolve()
        main = root / project
        caller = root / "caller"
        shims = root / "bin"
        log = root / "calls.jsonl"
        state = root / "session.json"
        tracker_state = root / "tracker.json"
        bucket_state = root / "bucket.txt"
        project_slug = project_slug or project.lower()
        worker_name = f"{project_slug}-33"
        worker = root / f"{project}-worktrees" / worker_name
        branch = f"agt/{worker_name}"
        session_name = f"{project_slug} #33"

        main.mkdir()
        git(main, "init", "-b", "main")
        git(main, "config", "user.name", "Smoke")
        git(main, "config", "user.email", "smoke@example.com")
        (main / ".veans.yml").write_text(
            "project_id: 6\nview_id: 24\nbuckets:\n"
            "    todo: 24\n    in_progress: 25\n    in_review: 27\n"
            "    done: 26\n    scrapped: 28\n"
        )
        (main / "tracked").write_text("base\n")
        git(main, "add", "-f", ".veans.yml", "tracked")
        git(main, "commit", "-m", "base")
        git(main, "worktree", "add", "-b", "feature", str(caller))
        write_shims(shims)
        if scenario == "js_codex":
            (shims / "codex").rename(shims / "codex.js")
            (shims / "codex").symlink_to("codex.js")
            shutil.copy2(shims / "codex.js", shims / "node")

        env = os.environ.copy()
        env.update({
            "PATH": f"{shims}{os.pathsep}{env['PATH']}",
            "AGTERMCTL": str(shims / "agtermctl"),
            "AGTERM_ENABLED": "1",
            "AGTERM_SESSION_ID": "caller-session",
            "AGTERM_WINDOW_ID": "caller-window",
            "AGTERM_SOCKET": str(root / "agterm.sock"),
            "SMOKE_LOG": str(log),
            "SMOKE_STATE": str(state),
            "SMOKE_TRACKER_STATE": str(tracker_state),
            "SMOKE_BUCKET_STATE": str(bucket_state),
            "SMOKE_WORKER": str(worker),
            "SMOKE_BRANCH": branch,
            "SMOKE_CODEX": str(shims / "codex"),
            "SMOKE_SCENARIO": scenario,
        })
        common = Path(git(caller, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        yield {
            "root": root,
            "main": main,
            "caller": caller,
            "shims": shims,
            "log": log,
            "state": state,
            "tracker_state": tracker_state,
            "bucket_state": bucket_state,
            "worker": worker,
            "worker_name": worker_name,
            "branch": branch,
            "session_name": session_name,
            "env": env,
            "common": common,
        }


def calls(case: dict[str, Any]) -> list[dict[str, Any]]:
    log = case["log"]
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def set_claimed(case: dict[str, Any], bucket: int = 25, labels: list[str] | None = None) -> None:
    titles = {25: "In Progress", 26: "Done", 27: "In Review", 28: "Scrapped"}
    case["tracker_state"].write_text(json.dumps({
        "project_id": 6,
        "index": 33,
        "identifier": "#33",
        "done": bucket in {26, 28},
        "buckets": [{"id": bucket, "title": titles[bucket], "project_view_id": 24}],
        "labels": [
            {"title": title}
            for title in ([f"veans:branch:{case['branch']}"] if labels is None else labels)
        ],
    }))


def happy_path(
    task_id: str = "33",
    scenario: str = "happy",
    project: str = "sample",
    project_slug: str | None = None,
) -> None:
    with smoke_case(scenario, project, project_slug) as case:
        caller = case["caller"]
        env = case["env"]
        worker = case["worker"]
        shims = case["shims"]
        display_id = task_id if "-" in task_id else "#33"

        result = invoke(caller, env, "start", task_id)
        assert result.returncode == 0, result.stderr
        assert f"ticket={display_id}" in result.stdout, result.stdout
        assert f"worker={case['worker_name']}" in result.stdout, result.stdout
        assert f"worktree={worker}" in result.stdout, result.stdout
        assert "session=new-session" in result.stdout, result.stdout
        assert git(worker, "branch", "--show-current") == case["branch"]
        assert git(worker, "rev-parse", "HEAD") == git(caller, "rev-parse", "HEAD")

        logged = calls(case)
        operations = [(item["cmd"], item["args"][:2]) for item in logged]
        assert operations == [
            ("veans", ["api", "GET"]),
            ("veans", ["show", display_id]),
            ("veans", ["claim", display_id]),
            ("agtermctl", ["tree", "--json"]),
            ("agtermctl", ["session", "new"]),
            ("agtermctl", ["tree", "--json"]),
            ("agtermctl", ["session", "type"]),
        ], operations
        assert Path(logged[2]["cwd"]) == worker, logged[2]
        session_args = logged[4]["args"]
        assert session_args[session_args.index("--after") + 1] == "caller-session"
        assert session_args[session_args.index("--window") + 1] == "caller-window"
        assert session_args[session_args.index("--name") + 1] == case["session_name"]
        argv = shlex.split(session_args[session_args.index("--command") + 1])
        assert argv[:2] == ["/bin/zsh", "-lc"], argv
        command = shlex.split(argv[2])
        if scenario == "js_codex":
            assert command == [
                "exec",
                str(shims / "node"),
                str(shims / "codex.js"),
                "-C",
                str(worker),
            ], command
        else:
            assert command == ["exec", str(shims / "codex"), "-C", str(worker)], command
        typed = logged[6]["args"]
        prompt = typed[2]
        assert prompt.startswith(f"Реализуй тикет Vikunja {display_id}."), prompt
        assert "\n" not in prompt and "\r" not in prompt, prompt
        assert typed[typed.index("--target") + 1] == "new-session", typed
        assert typed[typed.index("--window") + 1] == "caller-window", typed
        assert "must never enter argv" not in " ".join(command)
        assert not (case["common"] / "agt-ticket-locks" / case["worker_name"]).exists()


def picker_path() -> None:
    effects = (
        "may create Backlog · claim → In Progress · add branch label · "
        "Codex may comment and move to In Review"
    )
    with smoke_case() as case:
        result = invoke(case["caller"], case["env"], "start")
        assert result.returncode == 0, result.stderr
        logged = calls(case)
        picker = next(item for item in logged if item["cmd"] == "agtermctl" and item["args"][:1] == ["pick"])
        assert picker["args"][picker["args"].index("--prompt") + 1] == (
            "Start ticket — selection approves Vikunja changes"
        ), picker
        rows = json.loads(picker["stdin"])
        assert rows == [
            {"id": "#37", "label": "#37  Fresh backlog task", "subtitle": f"Backlog · {effects}"},
            {"id": "#33", "label": "#33  Backlog task", "subtitle": f"Backlog · {effects}"},
            {"id": "#38", "label": "#38  Fresh todo task", "subtitle": f"To-Do · {effects}"},
            {"id": "#34", "label": "#34  Todo task", "subtitle": f"To-Do · {effects}"},
        ], rows
        assert ("veans", ["show", "#33"]) in [
            (item["cmd"], item["args"][:2]) for item in logged
        ]

    with smoke_case("picker_todo") as case:
        result = invoke(case["caller"], case["env"], "start")
        assert result.returncode == 0, result.stderr
        picker = next(item for item in calls(case) if item["cmd"] == "agtermctl" and item["args"][:1] == ["pick"])
        rows = json.loads(picker["stdin"])
        assert next(row for row in rows if row["id"] == "#33")["subtitle"] == (
            f"To-Do · {effects}"
        ), rows

    for scenario in ("picker_empty", "picker_cancel", "picker_unknown"):
        with smoke_case(scenario) as case:
            result = invoke(case["caller"], case["env"], "start")
            assert result.returncode == 1, (scenario, result.stderr)
            assert not any(item["args"][:1] == ["claim"] for item in calls(case) if item["cmd"] == "veans")

    with smoke_case("missing_backlog_picker") as case:
        result = invoke(case["caller"], case["env"], "start")
        assert result.returncode == 0, result.stderr
        logged = calls(case)
        picker_index = next(
            index
            for index, item in enumerate(logged)
            if item["cmd"] == "agtermctl" and item["args"][:1] == ["pick"]
        )
        create_index = next(
            index
            for index, item in enumerate(logged)
            if item["cmd"] == "veans" and item["args"][:2] == ["api", "POST"]
        )
        assert picker_index < create_index, (picker_index, create_index, logged)

    with smoke_case("missing_backlog_cancel") as case:
        result = invoke(case["caller"], case["env"], "start")
        assert result.returncode == 1, result.stderr
        assert not any(
            item["cmd"] == "veans" and item["args"][:2] == ["api", "POST"]
            for item in calls(case)
        ), calls(case)


def creates_missing_backlog() -> None:
    with smoke_case("missing_backlog") as case:
        result = invoke(case["caller"], case["env"], "start", "33")
        assert result.returncode == 0, result.stderr
        api_calls = [item["args"] for item in calls(case) if item["cmd"] == "veans" and item["args"][:1] == ["api"]]
        assert [args[:2] for args in api_calls] == [
            ["api", "GET"],
            ["api", "POST"],
            ["api", "GET"],
        ], api_calls
        assert api_calls[1][2:4] == ["/projects/6/views/24/buckets", "--data"], api_calls[1]
        assert json.loads(api_calls[1][4]) == {"title": "Backlog"}, api_calls[1]


def local_tracker_config() -> None:
    with smoke_case() as case:
        git(case["caller"], "rm", "--cached", ".veans.yml")
        git(case["caller"], "commit", "-m", "keep tracker config local")
        result = invoke(case["caller"], case["env"], "start", "33")
        assert result.returncode == 0, result.stderr
        assert (case["worker"] / ".veans.yml").read_text() == (
            case["caller"] / ".veans.yml"
        ).read_text()
        assert git(case["caller"], "status", "--porcelain") == ""
        assert git(case["worker"], "status", "--porcelain") == ""
        assert "/.veans.yml" in (case["common"] / "info" / "exclude").read_text().splitlines()


def doing_claim_without_branch_label() -> None:
    with smoke_case("doing_without_branch_label") as case:
        result = invoke(case["caller"], case["env"], "start", "33")
        assert result.returncode == 0, result.stderr
        assert any(
            item["cmd"] == "veans"
            and item["args"] == ["update", "#33", "--label-add", "branch:agt/sample-33"]
            for item in calls(case)
        )

    with smoke_case("doing_without_branch_label") as case:
        git(case["main"], "worktree", "add", "-b", "agt/sample-33", str(case["worker"]))
        set_claimed(case, labels=[])
        state = json.loads(case["tracker_state"].read_text())
        state["buckets"][0]["title"] = "Doing"
        case["tracker_state"].write_text(json.dumps(state))
        result = invoke(case["caller"], case["env"], "start", "33")
        assert result.returncode == 0, result.stderr
        assert any(item["args"][:1] == ["update"] for item in calls(case))


def assert_safe_stop(case: dict[str, Any], result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert not any(
        item["cmd"] == "veans" and item["args"][:1] == ["claim"]
        or item["cmd"] == "agtermctl" and item["args"][:2] == ["session", "new"]
        for item in calls(case)
    ), calls(case)
    assert not (case["common"] / "agt-ticket-locks" / "sample-33").exists()


def preflight_and_tracker_stops() -> None:
    with smoke_case() as case:
        (case["caller"] / ".veans.yml").write_text(
            "project_id: 6\nview_id: 24\nbuckets:\n    todo: 24\n"
        )
        git(case["caller"], "add", ".veans.yml")
        git(case["caller"], "commit", "-m", "minimal tracker config")
        result = invoke(case["caller"], case["env"], "start", "33")
        assert result.returncode == 0, result.stderr

    configs = {
        "missing": None,
        "duplicate": "project_id: 6\nproject_id: 7\nview_id: 24\n",
        "nested": "  project_id: 6\nview_id: 24\n",
        "quoted": 'project_id: "6"\nview_id: 24\n',
        "zero": "project_id: 0\nview_id: 24\n",
        "noninteger": "project_id: six\nview_id: 24\n",
    }
    for name, contents in configs.items():
        with smoke_case() as case:
            config = case["caller"] / ".veans.yml"
            config.unlink() if contents is None else config.write_text(contents)
            result = invoke(case["caller"], case["env"], "start", "33")
            assert_safe_stop(case, result)
            assert name in configs

    for command_name in ("git", "veans", "agtermctl", "codex"):
        with smoke_case() as case:
            env = case["env"]
            env["PATH"] = f"{case['shims']}:/usr/bin:/bin"
            if command_name == "git":
                env["PATH"] = str(case["shims"])
            else:
                (case["shims"] / command_name).unlink()
                if command_name == "agtermctl":
                    env.pop("AGTERMCTL")
            result = invoke(case["caller"], env, "start", "33")
            assert_safe_stop(case, result)

    for missing in ("AGTERM_ENABLED", "AGTERM_SESSION_ID", "AGTERM_WINDOW_ID", "AGTERM_SOCKET"):
        with smoke_case() as case:
            case["env"].pop(missing)
            result = invoke(case["caller"], case["env"], "start", "33")
            assert_safe_stop(case, result)

    with smoke_case() as case:
        git(case["caller"], "checkout", "--detach")
        result = invoke(case["caller"], case["env"], "start", "33")
        assert_safe_stop(case, result)

    with smoke_case() as case:
        caller_head = git(case["caller"], "rev-parse", "HEAD")
        (case["caller"] / "tracked").write_text("unstaged\n")
        (case["caller"] / "staged").write_text("staged\n")
        git(case["caller"], "add", "staged")
        (case["caller"] / "untracked").write_text("dirty\n")
        result = invoke(case["caller"], case["env"], "start", "33")
        assert result.returncode == 0, result.stderr
        assert git(case["worker"], "rev-parse", "HEAD") == caller_head
        assert (case["worker"] / "tracked").read_text() == "base\n"
        assert not (case["worker"] / "staged").exists()
        assert not (case["worker"] / "untracked").exists()

    with smoke_case() as case:
        (case["caller"] / ".veans.yml").write_text(
            "project_id: 7\nview_id: 24\nbuckets:\n    todo: 24\n"
        )
        result = invoke(case["caller"], case["env"], "start", "33")
        assert_safe_stop(case, result)
        assert "tracked .veans.yml must match HEAD" in result.stderr, result.stderr

    tracker_scenarios = (
        "invalid_bucket_shape",
        "incomplete_buckets",
        "duplicate_backlog",
        "wrong_view",
        "wrong_project",
        "wrong_index",
        "done_ticket",
        "outside_backlog",
    )
    for scenario in tracker_scenarios:
        with smoke_case(scenario) as case:
            result = invoke(case["caller"], case["env"], "start", "33")
            assert_safe_stop(case, result)


def git_and_lock_stops() -> None:
    with smoke_case() as case:
        git(case["caller"], "branch", "agt/sample-33")
        result = invoke(case["caller"], case["env"], "start", "33")
        assert_safe_stop(case, result)

    with smoke_case() as case:
        case["worker"].mkdir(parents=True)
        result = invoke(case["caller"], case["env"], "start", "33")
        assert_safe_stop(case, result)

    with smoke_case() as case:
        git(case["main"], "worktree", "add", "-b", "registered", str(case["worker"]))
        shutil.rmtree(case["worker"])
        result = invoke(case["caller"], case["env"], "start", "33")
        assert_safe_stop(case, result)

    with smoke_case() as case:
        lock = case["common"] / "agt-ticket-locks" / "sample-33"
        lock.mkdir(parents=True)
        (lock / "owner.json").write_text('{"pid": 123}\n')
        result = invoke(case["caller"], case["env"], "start", "33")
        assert result.returncode == 1, result.stderr
        assert lock.exists(), "a stale lock must never be removed automatically"

    with smoke_case() as case:
        (case["common"] / "agt-ticket-locks").write_text("not a directory\n")
        result = invoke(case["caller"], case["env"], "start", "33")
        assert_safe_stop(case, result)
        assert "Traceback" not in result.stderr, result.stderr


def write_failing_git(case: dict[str, Any]) -> None:
    real_git = shutil.which("git")
    assert real_git
    source = f'''#!{sys.executable}
import os
import sys
if sys.argv[1:3] == ["worktree", "add"]:
    sys.exit(77)
os.execv({real_git!r}, [{real_git!r}, *sys.argv[1:]])
'''
    path = case["shims"] / "git"
    path.write_text(source)
    path.chmod(0o755)


def partial_failures() -> None:
    with smoke_case() as case:
        write_failing_git(case)
        result = invoke(case["caller"], case["env"], "start", "33")
        assert_safe_stop(case, result)
        assert "stage=locked" in result.stderr, result.stderr

    expected = {
        "claim_fail": "stage=worktree-created",
        "session_fail": "stage=claimed",
        "unrealized_session": "stage=session-created",
    }
    for scenario, stage in expected.items():
        with smoke_case(scenario) as case:
            result = invoke(case["caller"], case["env"], "start", "33")
            assert result.returncode == 1, result.stderr
            assert stage in result.stderr, result.stderr
            assert case["worker"].is_dir(), scenario
            assert git(case["worker"], "branch", "--show-current") == "agt/sample-33"
            assert not (case["common"] / "agt-ticket-locks" / "sample-33").exists()
            logged = calls(case)
            assert any(item["args"][:1] == ["claim"] for item in logged if item["cmd"] == "veans")
            if scenario != "claim_fail":
                assert any(item["args"][:2] == ["session", "new"] for item in logged)
            if scenario == "unrealized_session":
                assert "session=new-session" in result.stderr, result.stderr

    for signal_name in ("SIGINT", "SIGTERM", "SIGHUP"):
        with smoke_case(f"signal_{signal_name}") as case:
            result = invoke(case["caller"], case["env"], "start", "33")
            assert result.returncode == 128 + getattr(signal, signal_name), result
            assert "stage=worktree-created" in result.stderr, result.stderr
            assert "ticket=#33" in result.stderr, result.stderr
            assert "branch=agt/sample-33" in result.stderr, result.stderr
            assert f"worktree={case['worker']}" in result.stderr, result.stderr
            assert case["worker"].is_dir(), signal_name
            assert not (case["common"] / "agt-ticket-locks" / "sample-33").exists()


def retries_and_reconciliation() -> None:
    with smoke_case("claim_fail") as case:
        first = invoke(case["caller"], case["env"], "start", "33")
        assert first.returncode == 1, first.stderr
        case["env"]["SMOKE_SCENARIO"] = "happy"
        second = invoke(case["caller"], case["env"], "start", "33")
        assert second.returncode == 0, second.stderr
        registrations = git(case["main"], "worktree", "list", "--porcelain")
        assert registrations.count(f"worktree {case['worker']}") == 1, registrations

    with smoke_case("session_fail") as case:
        first = invoke(case["caller"], case["env"], "start", "33")
        assert first.returncode == 1, first.stderr
        (case["caller"] / "untracked").write_text("dirty\n")
        git(case["caller"], "checkout", "--detach")
        case["env"]["SMOKE_SCENARIO"] = "happy"
        second = invoke(case["caller"], case["env"], "start", "33")
        assert second.returncode == 0, second.stderr
        assert sum(item["args"][:2] == ["session", "new"] for item in calls(case) if item["cmd"] == "agtermctl") == 2

    with smoke_case() as case:
        git(case["caller"], "branch", "agt/sample-33")
        set_claimed(case)
        (case["caller"] / "untracked").write_text("dirty\n")
        result = invoke(case["caller"], case["env"], "start", "33")
        assert result.returncode == 0, result.stderr
        assert git(case["worker"], "branch", "--show-current") == "agt/sample-33"

    with smoke_case() as case:
        first = invoke(case["caller"], case["env"], "start", "33")
        assert first.returncode == 0, first.stderr
        second = invoke(case["caller"], case["env"], "start", "33")
        assert second.returncode == 0, second.stderr
        logged = calls(case)
        assert sum(item["args"][:2] == ["session", "new"] for item in logged if item["cmd"] == "agtermctl") == 1
        assert sum(item["args"][:2] == ["session", "type"] for item in logged if item["cmd"] == "agtermctl") == 1
        assert any(item["args"][:2] == ["session", "select"] for item in logged if item["cmd"] == "agtermctl")

    for scenario in ("non_codex_session", "multiple_sessions"):
        with smoke_case() as case:
            first = invoke(case["caller"], case["env"], "start", "33")
            assert first.returncode == 0, first.stderr
            case["env"]["SMOKE_SCENARIO"] = scenario
            second = invoke(case["caller"], case["env"], "start", "33")
            assert second.returncode == 1, (scenario, second.stderr)
            if scenario == "non_codex_session":
                assert 'name="sample #33"' in second.stderr, second.stderr
                assert "`veans show '#33'`" in second.stderr, second.stderr
                assert "`git worktree list --porcelain`" in second.stderr, second.stderr
            else:
                assert "new-session:sample #33:codex" in second.stderr, second.stderr
                assert "second-session:duplicate:codex" in second.stderr, second.stderr
            assert sum(
                item["args"][:2] == ["session", "new"]
                for item in calls(case)
                if item["cmd"] == "agtermctl"
            ) == 1

    for labels in ([], ["veans:branch:other"], ["veans:branch:agt/sample-33", "veans:branch:other"]):
        with smoke_case() as case:
            first = invoke(case["caller"], case["env"], "start", "33")
            assert first.returncode == 0, first.stderr
            set_claimed(case, labels=labels)
            second = invoke(case["caller"], case["env"], "start", "33")
            assert second.returncode == 1, (labels, second.stderr)
            assert sum(
                item["args"][:2] == ["session", "new"]
                for item in calls(case)
                if item["cmd"] == "agtermctl"
            ) == 1

    for scenario in ("in_review_ticket", "done_ticket", "scrapped_ticket"):
        with smoke_case(scenario) as case:
            result = invoke(case["caller"], case["env"], "start", "33")
            assert result.returncode == 1, (scenario, result.stderr)
            assert not case["worker"].exists(), scenario


def main() -> None:
    expect_usage("launch", "33")
    expect_usage("start", "0")
    expect_usage("start", "33", "extra")
    happy_path()
    happy_path("#33", "node_wrapper")
    happy_path("PROJECT-33")
    happy_path("33", "hostile_identifier")
    happy_path("33", "js_codex")
    happy_path(project="Other Project!", project_slug="other-project")
    picker_path()
    creates_missing_backlog()
    local_tracker_config()
    doing_claim_without_branch_label()
    preflight_and_tracker_stops()
    git_and_lock_stops()
    partial_failures()
    retries_and_reconciliation()
    print("smoke: public CLI scenarios passed")


if __name__ == "__main__":
    main()
