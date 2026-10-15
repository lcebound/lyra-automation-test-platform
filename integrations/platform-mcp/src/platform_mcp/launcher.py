"""Start or reuse the local MCP companion without exposing platform credentials."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def _probe(endpoint: str) -> None:
    async with httpx2.AsyncClient(timeout=2, trust_env=False) as client:
        async with streamable_http_client(endpoint, http_client=client) as (read, write):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                if initialized.server_info.name != 'Lyra Game Test Platform':
                    raise ValueError('The MCP port belongs to another server')
                tools = {tool.name for tool in (await session.list_tools()).tools}
                if not {'gt_capabilities_list', 'gt_runs_submit', 'gt_evidence_read'} <= tools:
                    raise ValueError('The MCP service does not expose the Lyra tools')


def _listening(port: int) -> bool:
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.2):
            return True
    except OSError:
        return False


def ensure_server(backend_url: str, port: int, project: str, runtime_dir: Path) -> dict:
    parsed = urlsplit(backend_url)
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or parsed.path not in {'', '/'}):
        raise ValueError('Backend URL must be an HTTP(S) origin without credentials')
    if not 1 <= port <= 65535 or not project.strip():
        raise ValueError('A valid MCP port and project are required')
    backend_url = backend_url.rstrip('/')
    endpoint = f'http://127.0.0.1:{port}/mcp'
    runtime_dir.mkdir(parents=True, exist_ok=True)
    record = runtime_dir / f'{port}.json'
    if _listening(port):
        try:
            asyncio.run(asyncio.wait_for(_probe(endpoint), timeout=5))
        except Exception:
            raise RuntimeError('MCP port is occupied by an incompatible or unresponsive service') from None
        previous = json.loads(record.read_text(encoding='utf-8')) if record.is_file() else {}
        if previous and (previous.get('backend_url'), previous.get('project')) != (backend_url, project):
            raise RuntimeError('MCP already serves another backend/project; use another -McpPort or -SkipMcp')
        return {'endpoint': endpoint, 'pid': previous.get('pid'), 'reused': True}

    env = {**os.environ, 'PLATFORM_API_URL': backend_url, 'PLATFORM_PROJECT_ID': project,
           'MCP_TRANSPORT': 'streamable-http', 'MCP_HOST': '127.0.0.1', 'MCP_PORT': str(port),
           'MCP_PATH': '/mcp', 'PYTHONUTF8': '1'}
    env['PLATFORM_SERVICE_TOKEN'] = env.get('AGENT_SERVICE_TOKEN') or env.get('PLATFORM_SERVICE_TOKEN', '')
    source = str(Path(__file__).resolve().parents[1])
    env['PYTHONPATH'] = source + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    log_path = runtime_dir / f'{port}.log'
    with log_path.open('a', encoding='utf-8') as log:
        process = subprocess.Popen(
            [sys.executable, '-m', 'platform_mcp.server'], env=env, stdout=log, stderr=log,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            start_new_session=os.name != 'nt',
        )
    try:
        deadline = time.monotonic() + 15
        while True:
            if process.poll() is not None:
                raise RuntimeError('Lyra MCP exited before becoming ready; inspect its runtime log')
            if _listening(port):
                asyncio.run(asyncio.wait_for(_probe(endpoint), timeout=5))
                break
            if time.monotonic() >= deadline:
                raise RuntimeError('Lyra MCP startup timed out')
            time.sleep(0.1)
        state = {'endpoint': endpoint, 'pid': process.pid, 'backend_url': backend_url,
                 'project': project, 'reused': False}
        temporary = record.with_suffix('.tmp')
        temporary.write_text(json.dumps(state), encoding='utf-8')
        temporary.replace(record)
        return state
    except BaseException:
        with suppress(OSError):
            process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
        raise


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--backend-url', required=True)
    parser.add_argument('--port', type=int, default=8010)
    parser.add_argument('--project', default='default')
    parser.add_argument('--runtime-dir', type=Path, required=True)
    args = parser.parse_args()
    try:
        state = ensure_server(args.backend_url, args.port, args.project, args.runtime_dir)
    except Exception as error:
        # Keep configuration values and credentials out of failure output.
        print(f'Lyra MCP startup failed ({type(error).__name__}): {error}', file=sys.stderr)
        raise SystemExit(1) from None
    print(json.dumps(state))


if __name__ == '__main__':
    main()
