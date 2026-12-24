import asyncio
import json
import os
from typing import Any

from app.util.local_cli import resolve_cli, stop_cli, subprocess_kwargs


async def read_rate_limits(timeout_sec: float = 20.0) -> dict[str, Any]:
    """Use the Codex app-server handshake, including a deadline for silent servers."""
    exe = resolve_cli("codex")
    if not exe:
        raise FileNotFoundError("codex CLI not found")

    command = [exe, "app-server", "--stdio"]
    if os.name == "nt":
        command.insert(1, "--no-daemon")

    proc = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        **subprocess_kwargs(),
    )
    assert proc.stdin and proc.stdout

    async def send(message: dict) -> None:
        proc.stdin.write(json.dumps(message).encode() + b"\n")
        await proc.stdin.drain()

    async def response(request_id: int) -> dict:
        while line := await proc.stdout.readline():
            try:
                message = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(message, dict) or message.get("id") != request_id:
                continue
            if not isinstance(message.get("result"), dict):
                raise RuntimeError("Codex request failed. Check Codex sign-in.")
            return message["result"]
        raise RuntimeError("Codex app-server exited before replying")

    try:
        async with asyncio.timeout(timeout_sec):
            await send({
                "id": 1, "method": "initialize",
                "params": {"clientInfo": {"name": "ai-quotas", "title": "AI Quotas", "version": "0.1.0"}},
            })
            await response(1)
            await send({"method": "initialized", "params": {}})
            await send({"id": 2, "method": "account/rateLimits/read", "params": {}})
            return await response(2)
    finally:
        await stop_cli(proc)
