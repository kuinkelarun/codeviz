"""
CodeVis WebSocket Server
Watches a directory, re-parses on file changes, and broadcasts graph updates.

Usage:
    python server.py <workspace_dir> <port>

Requires:
    pip install websockets watchdog
"""

import asyncio
import json
import sys
import time
import threading
import os
from pathlib import Path

try:
    import websockets
    from websockets.server import serve
except ImportError:
    print("ERROR: websockets not installed. Run: pip install websockets watchdog", flush=True)
    sys.exit(1)

try:
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler
except ImportError:
    print("ERROR: watchdog not installed. Run: pip install websockets watchdog", flush=True)
    sys.exit(1)

from analyzer import analyze_directory, trace_variable

# ── State ──────────────────────────────────────────────────────────────────────

connected: set = set()
current_graph: dict | None = None
workspace_dir: str = "."
_reparse_scheduled = False
_reparse_lock = threading.Lock()

WATCH_EXTS = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs"}
IGNORE_DIRS = {"node_modules", "__pycache__", ".git", ".venv", "venv", "dist", "build"}


# ── Broadcasting ───────────────────────────────────────────────────────────────

async def broadcast(message: dict):
    if not connected:
        return
    payload = json.dumps(message)
    dead = set()
    for ws in list(connected):
        try:
            await ws.send(payload)
        except Exception:
            dead.add(ws)
    connected.difference_update(dead)


# ── Parsing ────────────────────────────────────────────────────────────────────

async def reparse_and_broadcast():
    global current_graph, _reparse_scheduled
    with _reparse_lock:
        _reparse_scheduled = False
    try:
        t0 = time.perf_counter()
        graph = analyze_directory(workspace_dir)
        elapsed = time.perf_counter() - t0
        current_graph = graph
        msg = {"type": "graph_update", "data": graph}
        await broadcast(msg)
        meta = graph.get("meta", {})
        print(
            f"[codevis] Parsed {meta.get('file_count', 0)} files, "
            f"{meta.get('edge_count', 0)} edges in {elapsed*1000:.0f}ms",
            flush=True,
        )
    except Exception as e:
        err_msg = {"type": "error", "message": str(e)}
        await broadcast(err_msg)
        print(f"[codevis] Parse error: {e}", flush=True)


# ── WebSocket Handler ──────────────────────────────────────────────────────────

async def handler(websocket):
    connected.add(websocket)
    print(f"[codevis] Client connected ({len(connected)} total)", flush=True)
    try:
        # Send current graph immediately on connect
        if current_graph:
            await websocket.send(json.dumps({"type": "graph_update", "data": current_graph}))
        # Keep connection alive, listen for ping/requests
        async for raw in websocket:
            try:
                msg = json.loads(raw)
                if msg.get("type") == "refresh":
                    await reparse_and_broadcast()
                elif msg.get("type") == "trace_variable":
                    variable = msg.get("variable", "").strip()
                    if variable:
                        result = trace_variable(workspace_dir, variable)
                        await websocket.send(json.dumps({"type": "trace_result", **result}))
            except json.JSONDecodeError:
                pass
    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        connected.discard(websocket)
        print(f"[codevis] Client disconnected ({len(connected)} remaining)", flush=True)


# ── File Watcher ───────────────────────────────────────────────────────────────

class ChangeHandler(FileSystemEventHandler):
    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        self._timer: threading.Timer | None = None

    def on_any_event(self, event):
        if event.is_directory:
            return
        path = event.src_path
        # Ignore files in ignored dirs
        parts = Path(path).parts
        if any(p in IGNORE_DIRS for p in parts):
            return
        if not any(path.endswith(ext) for ext in WATCH_EXTS):
            return
        self._debounce()

    def _debounce(self):
        if self._timer:
            self._timer.cancel()
        self._timer = threading.Timer(0.4, self._trigger)
        self._timer.daemon = True
        self._timer.start()

    def _trigger(self):
        asyncio.run_coroutine_threadsafe(reparse_and_broadcast(), self.loop)


# ── Main ───────────────────────────────────────────────────────────────────────

async def main():
    global workspace_dir

    workspace_dir = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8765

    workspace_dir = str(Path(workspace_dir).resolve())

    print(f"[codevis] Server starting on ws://localhost:{port}", flush=True)
    print(f"[codevis] Watching workspace: {workspace_dir}", flush=True)

    # Initial parse before starting server
    await reparse_and_broadcast()

    # Start file watcher
    loop = asyncio.get_running_loop()
    event_handler = ChangeHandler(loop)
    observer = Observer()
    observer.schedule(event_handler, workspace_dir, recursive=True)
    observer.start()
    print(f"[codevis] File watcher active", flush=True)

    # Start WebSocket server
    async with serve(handler, "localhost", port):
        print(f"[codevis] Ready — ws://localhost:{port}", flush=True)
        # Signal to parent process (VS Code extension) that we're ready
        print("CODEVIS_READY", flush=True)
        await asyncio.Future()  # run forever


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("[codevis] Shutting down", flush=True)
