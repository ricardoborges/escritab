"""Desktop sidecar server entrypoint launched by Tauri v2.

Binds an ephemeral (or requested) localhost port without race conditions, emits a JSON readiness
event on stdout for the Tauri host, and shuts down automatically if the parent Tauri process exits.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import threading
import time
from typing import Optional

import uvicorn

from app.main import create_app
from app.paths import prepend_bundled_bins


def _watch_parent_process(parent_pid: int, on_parent_exit) -> None:
    """Wait until parent_pid terminates, then invoke on_parent_exit()."""
    if parent_pid <= 0:
        return
    if sys.platform == "win32":
        import ctypes

        SYNCHRONIZE = 0x00100000
        INFINITE = 0xFFFFFFFF
        WAIT_OBJECT_0 = 0x00000000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(parent_pid))
        if handle:
            try:
                res = kernel32.WaitForSingleObject(handle, INFINITE)
                if res == WAIT_OBJECT_0:
                    on_parent_exit()
                    return
            finally:
                kernel32.CloseHandle(handle)
        # Fallback if OpenProcess was denied for any reason
        STILL_ACTIVE = 259
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        while True:
            h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(parent_pid))
            if not h:
                on_parent_exit()
                return
            code = ctypes.c_ulong(0)
            ok = kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            kernel32.CloseHandle(h)
            if not ok or code.value != STILL_ACTIVE:
                on_parent_exit()
                return
            time.sleep(2.0)
    else:
        while True:
            try:
                os.kill(parent_pid, 0)
            except OSError:
                on_parent_exit()
                return
            time.sleep(2.0)


class _SidecarServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, bound_host: str, bound_port: int) -> None:
        super().__init__(config)
        self._bound_host = bound_host
        self._bound_port = bound_port

    async def startup(self, sockets: Optional[list[socket.socket]] = None) -> None:
        await super().startup(sockets=sockets)
        payload = {
            "event": "ready",
            "host": self._bound_host,
            "port": self._bound_port,
            "url": f"http://{self._bound_host}:{self._bound_port}",
            "pid": os.getpid(),
        }
        stream = sys.__stdout__ or sys.stdout
        if stream is not None:
            stream.write(json.dumps(payload) + "\n")
            stream.flush()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="EscriTab desktop backend sidecar")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0, help="0 = pick a free ephemeral port")
    parser.add_argument("--parent-pid", type=int, default=0, help="Exit if this parent PID dies")
    args = parser.parse_args(argv)

    os.environ.setdefault("ESCRITAB_PYTHON", sys.executable)
    prepend_bundled_bins()

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((args.host, args.port))
    sock.listen(128)
    sock.setblocking(False)
    actual_port = int(sock.getsockname()[1])

    fastapi_app = create_app()
    config = uvicorn.Config(
        app=fastapi_app,
        host=args.host,
        port=actual_port,
        log_level="warning",
        access_log=False,
    )
    server = _SidecarServer(config=config, bound_host=args.host, bound_port=actual_port)

    if args.parent_pid > 0:
        def _shutdown() -> None:
            server.should_exit = True
            time.sleep(3.0)
            os._exit(0)

        t = threading.Thread(target=_watch_parent_process, args=(args.parent_pid, _shutdown), daemon=True)
        t.start()

    try:
        asyncio.run(server.serve(sockets=[sock]))
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
