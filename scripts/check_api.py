"""Check the HTTP readiness endpoint on a private loopback socket."""

from __future__ import annotations

import asyncio
import socket

import httpx
import uvicorn

from dyadtetrade.api.main import app
from dyadtetrade.core.config import ExecutionMode, get_settings


async def main() -> None:
    settings = get_settings()
    if (
        settings.execution_mode not in {ExecutionMode.DISABLED, ExecutionMode.PAPER}
        or settings.enable_live_trading
        or settings.enable_qmt_live_trading
    ):
        raise RuntimeError("readiness diagnostics require disabled or paper mode")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(60):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("API stopped before startup completed")
                    await asyncio.sleep(0.1)
                async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                    response = await client.get(f"http://127.0.0.1:{port}/api/v1/ready")
                    response.raise_for_status()
                    state = response.json()
            if state["status"] != "ready" or state["live_trading_enabled"] is not False:
                raise RuntimeError("API is not ready with live trading disabled")
            print("HTTP readiness passed with live trading disabled")
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=15)


if __name__ == "__main__":
    asyncio.run(main())
