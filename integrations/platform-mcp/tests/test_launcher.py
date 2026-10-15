import json
import os
from pathlib import Path
import signal
import shutil
import socket
import subprocess
import sys
from threading import Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import time

import pytest

from platform_mcp.launcher import _listening, ensure_server


def free_port():
    with socket.socket() as server:
        server.bind(('127.0.0.1', 0))
        return server.getsockname()[1]


def stop_owned_process(process_id, port):
    os.kill(process_id, signal.SIGTERM)
    deadline = time.monotonic() + 5
    while _listening(port) and time.monotonic() < deadline:
        time.sleep(0.05)


def test_launcher_starts_real_mcp_reuses_it_and_rejects_other_backend(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_SERVICE_TOKEN', 'test-service-token-never-log')
    port = free_port()
    state = ensure_server('http://127.0.0.1:19999', port, 'game-a', tmp_path)
    try:
        assert state['reused'] is False and state['pid'] > 0
        reused = ensure_server('http://127.0.0.1:19999', port, 'game-a', tmp_path)
        assert reused['reused'] is True and reused['pid'] == state['pid']
        with pytest.raises(RuntimeError, match='another backend/project'):
            ensure_server('http://127.0.0.1:19998', port, 'game-a', tmp_path)
        with pytest.raises(RuntimeError, match='another backend/project'):
            ensure_server('http://127.0.0.1:19999', port, 'other', tmp_path)
        assert _listening(port)
        record = json.loads((tmp_path / f'{port}.json').read_text())
        assert record['backend_url'] == 'http://127.0.0.1:19999'
        assert 'test-service-token-never-log' not in (tmp_path / f'{port}.json').read_text()
        assert 'test-service-token-never-log' not in (tmp_path / f'{port}.log').read_text()
    finally:
        stop_owned_process(state['pid'], port)


def test_launcher_does_not_reuse_or_kill_a_non_mcp_service(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header('content-type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"status":"healthy"}')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(RuntimeError, match='incompatible or unresponsive'):
            ensure_server('http://127.0.0.1:19999', server.server_port, 'game-a', tmp_path)
        assert _listening(server.server_port)
        assert not list(tmp_path.glob('*.json'))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_launcher_rejects_credentials_in_backend_url_before_starting(tmp_path):
    with pytest.raises(ValueError, match='without credentials'):
        ensure_server('http://user:private@localhost:19999', free_port(), 'game-a', tmp_path)
    assert not list(tmp_path.iterdir())


def test_powershell_start_helper_starts_and_reuses_the_mcp_service(tmp_path):
    shell = shutil.which('pwsh') or shutil.which('powershell')
    if not shell:
        pytest.skip('PowerShell is unavailable')
    root = Path(__file__).resolve().parents[3]
    harness = tmp_path / 'start.ps1'
    harness.write_text('''param($PlatformRoot, $McpPython, $McpPort, $RuntimeDirectory)
$ErrorActionPreference = 'Stop'
$result = & (Join-Path $PlatformRoot 'scripts/start_platform_mcp.ps1') `
    -Root $PlatformRoot -PythonPath $McpPython -Port $McpPort `
    -BackendUrl 'http://127.0.0.1:19999' -RuntimeDirectory $RuntimeDirectory
$result | ConvertTo-Json -Compress
''', encoding='utf-8')
    port = free_port()

    def launch():
        result = subprocess.run(
            [shell, '-NoProfile', '-File', str(harness), '-PlatformRoot', str(root),
             '-McpPython', sys.executable, '-McpPort', str(port),
             '-RuntimeDirectory', str(tmp_path / 'runtime')],
            capture_output=True, text=True, encoding='utf-8', timeout=30, check=True,
        )
        return json.loads(result.stdout.splitlines()[-1])

    state = launch()
    try:
        assert state['reused'] is False
        reused = launch()
        assert reused['reused'] is True and reused['pid'] == state['pid']
    finally:
        stop_owned_process(state['pid'], port)
