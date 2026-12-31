"""The hook client for whitney watch (whitney/watch_client.py), which Claude Code runs on every tool call."""

import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from deletes import remove_tree
from whitney import watch_client

CLIENT = Path(watch_client.__file__)


def run_main(argv: list[str], stdin: str) -> tuple[int, str]:
    out = io.StringIO()
    code = watch_client.main(argv, io.StringIO(stdin), out)
    return code, out.getvalue()


class FakeWatcher:
    """A socket that records what it was sent and answers with `reply` (raw bytes), then with `rest` if the client is still there."""

    def __init__(self, path: str, reply: bytes, rest: bytes = b""):
        self.received = b""
        self.cut_off = False
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(1)
        self.reply, self.rest = reply, rest
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        conn, _ = self.sock.accept()
        with conn:
            while not self.received.endswith(b"\n"):
                chunk = conn.recv(65536)
                if not chunk:
                    break
                self.received += chunk
            try:
                conn.sendall(self.reply)
                if self.rest and not self._hung_up(conn):
                    conn.sendall(self.rest)
            except BrokenPipeError:
                self.cut_off = True

    @staticmethod
    def _hung_up(conn: socket.socket) -> bool:
        """Whether the client closes its end within 3 seconds, which one that has stopped reading does at once."""
        conn.settimeout(3)
        try:
            return conn.recv(1) == b""
        except TimeoutError:
            return False

    def close(self):
        self.thread.join(timeout=5)
        self.sock.close()


@pytest.fixture
def runtime(monkeypatch):
    """A private runtime folder with a short path, so a socket in it stays within the length a Unix socket allows."""
    import tempfile

    folder = Path(tempfile.mkdtemp(prefix="w", dir="/tmp"))
    folder.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(folder))
    yield folder
    remove_tree(folder, ignore_errors_because="a watcher thread can still be closing its socket there")


def test_the_socket_path_depends_only_on_the_projects_real_path(runtime, tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    link = tmp_path / "link"
    link.symlink_to(project)
    path = watch_client.socket_path(str(project))
    assert path == watch_client.socket_path(str(link))
    assert path != watch_client.socket_path(str(tmp_path))
    assert Path(path).parent == runtime
    assert Path(path).name.startswith("whitney-watch-") and len(Path(path).name) == len("whitney-watch-") + 16 + len(".sock")


def test_without_a_runtime_folder_the_socket_goes_in_a_per_user_temp_folder(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(watch_client.tempfile, "gettempdir", lambda: "/var/tmp")
    assert Path(watch_client.socket_path(str(tmp_path))).parent == Path(f"/var/tmp/whitney-{os.getuid()}")


def test_the_request_keeps_only_the_fields_the_watcher_reads_with_long_strings_cut():
    hook = {
        "hook_event_name": "PostToolUse",
        "session_id": "s",
        "tool_name": "Write",
        "tool_input": {"file_path": "a.py", "content": "x" * 20_000, "lines": ["y" * 20_000, 3]},
        "tool_use_id": "t",
        "tool_response": {"big": "z" * 20_000},
        "transcript_path": "/home/someone/.claude/projects/x.jsonl",
    }
    sent = json.loads(watch_client.request(hook))
    assert set(sent) == {"hook_event_name", "session_id", "tool_name", "tool_input", "tool_use_id"}
    assert sent["tool_input"]["content"] == "x" * watch_client.MAX_STRING
    assert sent["tool_input"]["lines"] == ["y" * watch_client.MAX_STRING, 3]
    assert watch_client.request(hook).endswith(b"\n")


@pytest.mark.parametrize(
    "answer, printed",
    [
        ({"systemMessage": "hello"}, '{"systemMessage": "hello"}'),
        ({"systemMessage": "hello", "decision": "block", "hookSpecificOutput": {"additionalContext": "x"}}, '{"systemMessage": "hello"}'),
        ({"systemMessage": ""}, ""),
        ({"systemMessage": 3}, ""),
        ({}, ""),
    ],
)
def test_only_a_system_message_is_ever_printed(answer, printed):
    """Never a field that reaches the model, whatever the watcher sends: alerts only."""
    assert watch_client.output(answer) == printed


def test_the_watchers_alert_is_printed(runtime, tmp_path):
    fake = FakeWatcher(watch_client.socket_path(str(tmp_path)), b'{"systemMessage": "a rule wasn\'t followed"}\n')
    code, out = run_main(["--project", str(tmp_path)], json.dumps({"hook_event_name": "PostToolUse", "tool_use_id": "t"}))
    fake.close()
    assert code == 0
    assert json.loads(out) == {"systemMessage": "a rule wasn't followed"}
    assert json.loads(fake.received) == {"hook_event_name": "PostToolUse", "tool_use_id": "t"}


def test_a_reply_over_the_cap_is_cut_off_and_refused(runtime, tmp_path):
    path = watch_client.socket_path(str(tmp_path))
    fake = FakeWatcher(path, b'{"systemMessage": "' + b"m" * (watch_client.MAX_REPLY * 4) + b'"}\n')
    with pytest.raises(ValueError):
        watch_client.ask(path, b"{}\n")
    fake.close()


def test_a_reply_that_reaches_the_cap_unfinished_is_refused_without_waiting_for_the_rest(runtime, tmp_path):
    path = watch_client.socket_path(str(tmp_path))
    reply = json.dumps({"systemMessage": "m" * watch_client.MAX_REPLY}).encode() + b"\n"
    fake = FakeWatcher(path, reply[: watch_client.MAX_REPLY], rest=reply[watch_client.MAX_REPLY :])
    with pytest.raises(ValueError):
        watch_client.ask(path, b"{}\n", timeout=10)
    fake.close()


def test_a_reply_sent_in_pieces_is_read_whole(runtime, tmp_path):
    path = watch_client.socket_path(str(tmp_path))
    message = "m" * (watch_client.MAX_REPLY // 2)
    fake = FakeWatcher(path, json.dumps({"systemMessage": message}).encode() + b"\n")
    assert watch_client.ask(path, b"{}\n") == {"systemMessage": message}
    fake.close()


def test_a_reply_that_isnt_an_object_prints_nothing(runtime, tmp_path):
    fake = FakeWatcher(watch_client.socket_path(str(tmp_path)), b"[1]\n")
    assert run_main(["--project", str(tmp_path)], "{}") == (0, "")
    fake.close()


def test_a_reply_cut_off_without_a_newline_still_counts(runtime, tmp_path):
    fake = FakeWatcher(watch_client.socket_path(str(tmp_path)), b'{"systemMessage": "partial"}')
    assert json.loads(run_main(["--project", str(tmp_path)], "{}")[1]) == {"systemMessage": "partial"}
    fake.close()


def test_asking_through_a_folder_others_can_open_is_refused_by_name(runtime):
    runtime.chmod(0o777)

    with pytest.raises(PermissionError, match=f"{runtime}/any.sock is in a folder others can open"):
        watch_client.ask(f"{runtime}/any.sock", b"{}\n")


@pytest.mark.parametrize("make_open", [
    lambda folder: folder.chmod(0o777),
    lambda folder: folder.chmod(0o710),
    lambda folder: (folder.rename(folder.with_name(folder.name + "-real")), folder.symlink_to(folder.with_name(folder.name + "-real"))),
])
def test_a_socket_in_a_folder_someone_else_could_have_made_is_never_written_to(runtime, tmp_path, monkeypatch, make_open):
    """In a shared /tmp, another user can make this user's folder first, and listen in it."""
    folder = runtime / "whitney"
    folder.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(folder))
    fake = FakeWatcher(watch_client.socket_path(str(tmp_path)), b'{"systemMessage": "is watching 1 rule"}\n')
    make_open(folder)

    starting = run_main(["--project", str(tmp_path)], json.dumps({"hook_event_name": "SessionStart"}))[1]
    working = run_main(["--project", str(tmp_path)], json.dumps({"hook_event_name": "PreToolUse", "tool_input": {"command": "x"}}))

    assert "isn't running" in starting
    assert working == (0, "")
    assert fake.received == b""


def test_with_no_watcher_a_tool_call_hook_prints_nothing(runtime, tmp_path):
    assert run_main(["--project", str(tmp_path)], json.dumps({"hook_event_name": "PostToolUse"})) == (0, "")


def test_with_no_watcher_session_start_says_the_project_isnt_watched(runtime, tmp_path):
    code, out = run_main(["--project", str(tmp_path)], json.dumps({"hook_event_name": "SessionStart"}))
    assert code == 0
    assert json.loads(out) == {"systemMessage": watch_client.NOT_RUNNING.format(project=tmp_path)}
    assert "isn't running" in out


@pytest.mark.parametrize("argv", [[], ["--project"], ["--dir", "x"], ["--project", "a", "b"]])
def test_bad_arguments_exit_0_silently(argv):
    assert run_main(argv, "{}") == (0, "")


@pytest.mark.parametrize("stdin", ["", "not json", "[1, 2]", "3"])
def test_bad_input_exits_0_silently(runtime, tmp_path, stdin):
    assert run_main(["--project", str(tmp_path)], stdin) == (0, "")


def test_a_watcher_that_never_answers_is_given_up_on(runtime, tmp_path):
    path = watch_client.socket_path(str(tmp_path))
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(path)
    listener.listen(1)
    started = time.monotonic()
    with pytest.raises(OSError):
        watch_client.ask(path, b"{}\n", timeout=0.3)
    assert time.monotonic() - started < 2
    listener.close()


def test_every_module_it_imports_is_in_the_standard_library():
    """Claude Code runs it as `python -I -S watch_client.py`, with no site-packages, so it may import nothing else.

    The live runs in docs/results/2026-11-15-watch-live/ ran it that way. This
    reads the module's imports rather than running it with -S, since under
    mutation testing the file is a mutated copy that imports mutmut.
    """
    imported = {value.__name__.split(".")[0] for value in vars(watch_client).values() if isinstance(value, types.ModuleType)}
    assert imported == {"hashlib", "json", "os", "socket", "sys", "tempfile"}
    assert imported <= sys.stdlib_module_names


def test_as_a_script_it_runs_by_path_outside_the_package(runtime, tmp_path):
    """Run by path, as the hook runs it, with no Whitney package on the module path."""
    done = subprocess.run(
        [sys.executable, "-I", str(CLIENT), "--project", str(tmp_path)],
        input=json.dumps({"hook_event_name": "SessionStart"}),
        capture_output=True,
        text=True,
        env={**os.environ, "XDG_RUNTIME_DIR": str(runtime)},
        timeout=30,
    )
    assert done.returncode == 0
    assert "isn't running" in json.loads(done.stdout)["systemMessage"]
    assert done.stderr == ""


def test_a_runtime_folder_too_long_for_a_socket_falls_back_to_the_temp_folder(monkeypatch, tmp_path):
    long = tmp_path / ("x" * 120)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(long))
    monkeypatch.setattr(watch_client.tempfile, "gettempdir", lambda: "/tmp")
    path = watch_client.socket_path(str(tmp_path))
    assert path.startswith(f"/tmp/whitney-{os.getuid()}/whitney-watch-")
    assert len(path.encode()) <= watch_client.MAX_SOCKET_PATH


def test_a_temp_folder_too_long_too_falls_back_to_tmp(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(watch_client.tempfile, "gettempdir", lambda: "/" + "y" * 120)
    assert watch_client.socket_path(str(tmp_path)).startswith(f"/tmp/whitney-{os.getuid()}/whitney-watch-")


def test_a_path_exactly_at_the_limit_is_kept(monkeypatch, tmp_path):
    name_length = len("/whitney-watch-") + 16 + len(".sock")
    folder = "/" + "z" * (watch_client.MAX_SOCKET_PATH - name_length - 1)
    monkeypatch.setenv("XDG_RUNTIME_DIR", folder)
    path = watch_client.socket_path(str(tmp_path))
    assert path.startswith(folder + "/") and len(path) == watch_client.MAX_SOCKET_PATH
    monkeypatch.setenv("XDG_RUNTIME_DIR", folder + "z")
    assert not watch_client.socket_path(str(tmp_path)).startswith(folder)


class SlowWatcher(FakeWatcher):
    """Sends its reply in two pieces with a pause between, then keeps the connection open."""

    def _serve(self):
        conn, _ = self.sock.accept()
        with conn:
            conn.recv(65536)
            half = len(self.reply) // 2
            conn.sendall(self.reply[:half])
            time.sleep(0.2)
            conn.sendall(self.reply[half:])
            time.sleep(1.5)


def test_a_reply_sent_in_two_pieces_is_put_together(runtime, tmp_path):
    path = watch_client.socket_path(str(tmp_path))
    fake = SlowWatcher(path, b'{"systemMessage": "first half and second half"}\n')
    started = time.monotonic()
    assert watch_client.ask(path, b"{}\n", timeout=1.0) == {"systemMessage": "first half and second half"}
    assert time.monotonic() - started < 1.0, "the client waited past the end of the reply"
    fake.close()


def test_a_reply_that_isnt_an_object_says_so(runtime, tmp_path):
    path = watch_client.socket_path(str(tmp_path))
    fake = FakeWatcher(path, b"[1]\n")
    with pytest.raises(ValueError) as error:
        watch_client.ask(path, b"{}\n")
    fake.close()
    assert str(error.value) == "the watcher's reply wasn't a JSON object"


@pytest.mark.parametrize("result, sent", [
    ({"stdout": "z", "backgroundTaskId": "b1"}, {"backgroundTaskId": "b1"}),
    ({"prompt": "z", "status": "async_launched"}, {"status": "async_launched"}),
    ({"status": "x" * 20_000}, {"status": "x" * watch_client.MAX_STRING}),
    ({"stdout": "z"}, None),
    ("text", None),
])  # fmt: skip
def test_only_what_says_a_call_goes_on_in_the_background_is_sent_of_its_result(result, sent):
    line = json.loads(watch_client.request({"hook_event_name": "PostToolUse", "tool_response": result}))

    assert line == {"hook_event_name": "PostToolUse"} | ({"tool_response": sent} if sent else {})


@pytest.mark.parametrize("event", ["PostToolUse", "PostToolUseFailure", "PreToolUse", "Stop"])
def test_a_check_that_outlasts_the_hook_says_where_its_answer_will_be(runtime, tmp_path, monkeypatch, event):
    monkeypatch.setattr(watch_client.ask, "__defaults__", (0.3,))
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(watch_client.socket_path(str(tmp_path)))
    listener.listen(1)

    code, out = run_main(["--project", str(tmp_path)], json.dumps({"hook_event_name": event}))
    listener.close()

    assert (code, json.loads(out)) == (0, {"systemMessage": watch_client.NOT_SHOWN})


@pytest.mark.parametrize("reply", [b"", b'{"systemMessage": "' + b"m" * (watch_client.MAX_REPLY * 4) + b'"}\n'], ids=["none", "too long"])
def test_an_answer_that_cant_be_shown_says_where_to_look(runtime, tmp_path, reply):
    fake = FakeWatcher(watch_client.socket_path(str(tmp_path)), reply)
    code, out = run_main(["--project", str(tmp_path)], json.dumps({"hook_event_name": "PostToolUse"}))
    fake.close()
    assert (code, json.loads(out)) == (0, {"systemMessage": watch_client.NOT_SHOWN})


@pytest.mark.parametrize("spare, kept", [(0, True), (-1, False)])
def test_a_tools_input_is_left_out_only_when_the_watcher_would_not_read_it_all(monkeypatch, spare, kept):
    hook = {"hook_event_name": "PostToolUse", "tool_use_id": "t1", "tool_input": {"texts": ["x"] * 50}, "tool_response": {"status": "async_launched"}}
    monkeypatch.setattr(watch_client, "MAX_REQUEST", len(json.dumps(hook)) + 1 + spare, raising=False)

    line = watch_client.request(hook)

    assert json.loads(line) == (hook if kept else {name: value for name, value in hook.items() if name != "tool_input"})
    assert len(line) <= watch_client.MAX_REQUEST


def test_a_request_still_too_long_without_the_tools_input_is_sent_as_it_is(monkeypatch):
    monkeypatch.setattr(watch_client, "MAX_REQUEST", 10, raising=False)
    assert json.loads(watch_client.request({"hook_event_name": "Stop", "tool_input": {}})) == {"hook_event_name": "Stop"}
