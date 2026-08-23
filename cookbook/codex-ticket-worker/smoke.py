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
USAGE = "usage: agt-ticket start ID"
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
log_path = Path(os.environ["SMOKE_LOG"])
with log_path.open("a") as stream:
    stream.write(json.dumps({"cmd": name, "args": args, "cwd": os.getcwd()}) + "\n")

if name == "veans":
    if args[:2] == ["api", "GET"]:
        items = [{"id": 91, "title": "Backlog", "project_view_id": 24}]
        if scenario == "missing_backlog":
            items = []
        elif scenario == "duplicate_backlog":
            items.append({"id": 92, "title": "Backlog", "project_view_id": 24})
        elif scenario == "wrong_view":
            items[0]["project_view_id"] = 99
        total = len(items) + (1 if scenario == "incomplete_buckets" else 0)
        if scenario == "invalid_bucket_shape":
            print(json.dumps([]))
        else:
            print(json.dumps({"items": items, "total": total}))
    elif args[:1] == ["show"]:
        identifier = "BAD\nINSTRUCTION" if scenario == "hostile_identifier" else (
            args[1] if "-" in args[1] else "#33"
        )
        print(json.dumps({
            "project_id": 7 if scenario == "wrong_project" else 6,
            "index": 34 if scenario == "wrong_index" else 33,
            "identifier": identifier,
            "done": scenario == "done_ticket",
            "title": "must never enter argv",
            "description": "must never enter argv",
            "buckets": [{
                "id": 92 if scenario == "outside_backlog" else 91,
                "title": "Backlog",
                "project_view_id": 24,
            }],
        }))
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
        print(json.dumps({
            "project_id": 6,
            "index": 33,
            "identifier": args[1],
            "done": False,
            "buckets": [{"id": 25, "project_view_id": 24}],
        }))
    else:
        print("unexpected veans call", file=sys.stderr)
        sys.exit(1)
elif name == "agtermctl":
    if args[:2] == ["session", "new"]:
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
        print(json.dumps({"result": {"id": state["id"]}}))
    elif args[:2] == ["tree", "--json"]:
        state = json.loads(Path(os.environ["SMOKE_STATE"]).read_text())
        command = shlex.split(state["command"])
        foreground = command
        if scenario == "node_wrapper":
            foreground = ["/usr/local/bin/node", os.environ["SMOKE_CODEX"], *command[1:]]
        print(json.dumps({"result": {"tree": {"workspaces": [{"sessions": [{
            "id": state["id"],
            "name": state["name"],
            "cwd": state["cwd"],
            "realized": scenario != "unrealized_session",
            "foreground": foreground,
        }]}]}}}))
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
def smoke_case(scenario: str = "happy") -> Iterator[dict[str, Any]]:
    with tempfile.TemporaryDirectory(prefix="agt-ticket-smoke-") as temporary:
        root = Path(temporary).resolve()
        main = root / "sample"
        caller = root / "caller"
        shims = root / "bin"
        log = root / "calls.jsonl"
        state = root / "session.json"
        worker = root / "sample-worktrees" / "p6-33"

        main.mkdir()
        git(main, "init", "-b", "main")
        git(main, "config", "user.name", "Smoke")
        git(main, "config", "user.email", "smoke@example.com")
        (main / ".veans.yml").write_text("project_id: 6\nview_id: 24\n")
        (main / "tracked").write_text("base\n")
        git(main, "add", ".veans.yml", "tracked")
        git(main, "commit", "-m", "base")
        git(main, "worktree", "add", "-b", "feature", str(caller))
        write_shims(shims)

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
            "SMOKE_WORKER": str(worker),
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
            "worker": worker,
            "env": env,
            "common": common,
        }


def calls(case: dict[str, Any]) -> list[dict[str, Any]]:
    log = case["log"]
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def happy_path(task_id: str = "33", scenario: str = "happy") -> None:
    with smoke_case(scenario) as case:
        caller = case["caller"]
        env = case["env"]
        worker = case["worker"]
        shims = case["shims"]
        display_id = task_id if "-" in task_id else "#33"

        result = invoke(caller, env, "start", task_id)
        assert result.returncode == 0, result.stderr
        assert f"ticket={display_id}" in result.stdout, result.stdout
        assert "worker=p6-33" in result.stdout, result.stdout
        assert f"worktree={worker}" in result.stdout, result.stdout
        assert "session=new-session" in result.stdout, result.stdout
        assert git(worker, "branch", "--show-current") == "agt/p6-33"
        assert git(worker, "rev-parse", "HEAD") == git(caller, "rev-parse", "HEAD")

        logged = calls(case)
        operations = [(item["cmd"], item["args"][:2]) for item in logged]
        assert operations == [
            ("veans", ["api", "GET"]),
            ("veans", ["show", display_id]),
            ("veans", ["claim", display_id]),
            ("agtermctl", ["session", "new"]),
            ("agtermctl", ["tree", "--json"]),
        ], operations
        assert Path(logged[2]["cwd"]) == worker, logged[2]
        session_args = logged[3]["args"]
        assert session_args[session_args.index("--after") + 1] == "caller-session"
        assert session_args[session_args.index("--window") + 1] == "caller-window"
        assert session_args[session_args.index("--name") + 1] == "p6-33"
        argv = shlex.split(session_args[session_args.index("--command") + 1])
        assert argv[:3] == [str(shims / "codex"), "-C", str(worker)], argv
        assert argv[3].startswith(f"Implement Vikunja ticket {display_id}."), argv[3]
        assert "must never enter argv" not in " ".join(argv)
        assert not (case["common"] / "agt-ticket-locks" / "p6-33").exists()


def assert_safe_stop(case: dict[str, Any], result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert not any(
        item["cmd"] == "veans" and item["args"][:1] == ["claim"]
        or item["cmd"] == "agtermctl" and item["args"][:2] == ["session", "new"]
        for item in calls(case)
    ), calls(case)
    assert not (case["common"] / "agt-ticket-locks" / "p6-33").exists()


def preflight_and_tracker_stops() -> None:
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
        (case["caller"] / "untracked").write_text("dirty\n")
        result = invoke(case["caller"], case["env"], "start", "33")
        assert_safe_stop(case, result)

    tracker_scenarios = (
        "invalid_bucket_shape",
        "incomplete_buckets",
        "missing_backlog",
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
        git(case["caller"], "branch", "agt/p6-33")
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
        lock = case["common"] / "agt-ticket-locks" / "p6-33"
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
            assert git(case["worker"], "branch", "--show-current") == "agt/p6-33"
            assert not (case["common"] / "agt-ticket-locks" / "p6-33").exists()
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
            assert "branch=agt/p6-33" in result.stderr, result.stderr
            assert f"worktree={case['worker']}" in result.stderr, result.stderr
            assert case["worker"].is_dir(), signal_name
            assert not (case["common"] / "agt-ticket-locks" / "p6-33").exists()


def main() -> None:
    expect_usage()
    expect_usage("launch", "33")
    expect_usage("start", "0")
    expect_usage("start", "33", "extra")
    happy_path()
    happy_path("#33", "node_wrapper")
    happy_path("PROJECT-33")
    happy_path("33", "hostile_identifier")
    preflight_and_tracker_stops()
    git_and_lock_stops()
    partial_failures()
    print("smoke: public CLI scenarios passed")


if __name__ == "__main__":
    main()
