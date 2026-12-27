import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from app.util.codex_app_server import read_rate_limits
from app.util.local_cli import communicate, resolve_cli, subprocess_kwargs

windows_only = pytest.mark.skipif(os.name != "nt", reason=".cmd wrappers exist only on Windows")


def _cmd_wrapper(folder: Path, body: str) -> tuple[Path, Path]:
    """Create a .cmd file that starts a long-running child. The child records its PID."""
    pid_file = folder / "child.pid"
    script = folder / "child.py"
    script.write_text(
        f"import json, os, sys, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\n{body}\ntime.sleep(60)\n"
    )
    wrapper = folder / "fake.cmd"
    wrapper.write_text(f'@"{sys.executable}" "{script}"\n')
    return wrapper, pid_file


def _is_running(pid_file: Path) -> bool:
    pid = pid_file.read_text()
    listing = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return pid in listing.split()


@windows_only
def test_timeout_stops_the_child_of_a_cmd_wrapper(tmp_path):
    wrapper, pid_file = _cmd_wrapper(tmp_path, "")

    async def exercise():
        proc = await asyncio.create_subprocess_exec(
            str(wrapper),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **subprocess_kwargs(),
        )
        while not pid_file.exists() or not pid_file.read_text():
            await asyncio.sleep(0.05)
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            await communicate(proc, 0.2)
        return time.monotonic() - started

    assert asyncio.run(exercise()) < 15
    assert not _is_running(pid_file)


@windows_only
def test_codex_reply_through_a_cmd_wrapper_survives_cleanup(tmp_path):
    reply = {"rateLimits": {"primary": {"usedPercent": 25}}}
    wrapper, pid_file = _cmd_wrapper(tmp_path, (
        "for line in sys.stdin:\n"
        "    request = json.loads(line)\n"
        "    if 'id' in request:\n"
        f"        print(json.dumps({{'id': request['id'], 'result': {json.dumps(reply)}}}), flush=True)\n"
        "    if request.get('id') == 2:\n"
        "        break"
    ))
    started = time.monotonic()
    with patch("app.util.codex_app_server.resolve_cli", return_value=str(wrapper)):
        assert asyncio.run(read_rate_limits(30)) == reply
    assert time.monotonic() - started < 45
    assert not _is_running(pid_file)


def test_claude_uses_known_install_before_path(tmp_path, monkeypatch):
    exe = tmp_path / "home" / ".local" / "bin" / "claude.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    monkeypatch.setattr(shutil, "which", lambda *_args, **_kwargs: "from-path")
    assert resolve_cli("claude", home=tmp_path / "home", local_app_data=tmp_path) == str(exe)


def test_grok_uses_known_install_before_path(tmp_path, monkeypatch):
    exe = tmp_path / ".grok" / "bin" / "grok.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    monkeypatch.setattr(shutil, "which", lambda *_args, **_kwargs: "from-path")
    assert resolve_cli("grok", home=tmp_path, local_app_data=None) == str(exe)


def test_agy_falls_back_to_path(tmp_path, monkeypatch):
    def which(name: str) -> str | None:
        return "agy-on-path" if name == "agy" else None

    monkeypatch.setattr(shutil, "which", which)
    assert resolve_cli("agy", home=tmp_path, local_app_data=tmp_path / "missing") == "agy-on-path"


def test_codex_prefers_newest_versioned_binary(tmp_path):
    bin_root = tmp_path / "OpenAI" / "Codex" / "bin"
    older = bin_root / "aaa" / "codex.exe"
    newer = bin_root / "bbb" / "codex.exe"
    older.parent.mkdir(parents=True)
    newer.parent.mkdir()
    older.write_bytes(b"a")
    newer.write_bytes(b"b")
    os.utime(older, (1, 1_000))
    os.utime(newer, (1, 2_000))
    direct = bin_root / "codex.exe"
    direct.write_bytes(b"c")
    os.utime(direct, (1, 9_000))

    found = resolve_cli("codex", home=tmp_path / "home", local_app_data=tmp_path)
    assert Path(found) == newer
