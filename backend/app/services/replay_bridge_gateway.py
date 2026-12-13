"""WebSocket ownership isolated from HTTP API processes."""
from __future__ import annotations
import asyncio
import logging
import re
from urllib.parse import urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from app.security import matches_any_api_token


class BridgeTokenLogFilter(logging.Filter):
    """Uvicorn's WebSocket acceptance log includes the complete query string."""
    pattern = re.compile(r"([?&](?:token|access_token)=)[^&\s\"]+", re.IGNORECASE)

    def filter(self, record):
        def redact(value):
            return self.pattern.sub(r"\1<redacted>", value) if isinstance(value, str) else value
        record.msg = redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(redact(value) for value in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: redact(value) for key, value in record.args.items()}
        return True


def install_bridge_log_redaction():
    for name in ("uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        if not any(isinstance(item, BridgeTokenLogFilter) for item in logger.filters):
            logger.addFilter(BridgeTokenLogFilter())


def websocket_token(websocket):
    return websocket.headers.get("x-lyra-token", "") or websocket.query_params.get("token", "")


async def serve_socket(hub, websocket, device_id):
    connection = await hub.attach(device_id, websocket)
    try:
        while True:
            hub.ingest(connection, await websocket.receive_text())
    except WebSocketDisconnect:
        pass
    except (ValueError, TypeError, KeyError):
        await websocket.close(code=1003, reason="Invalid Replay Bridge event")
    finally:
        hub.detach(connection)


def create_gateway_socket_router(hub, tokens):
    install_bridge_log_redaction()
    router = APIRouter()

    @router.websocket("/api/replay-bridge/ws")
    async def socket(websocket: WebSocket, device_id: str):
        if not device_id or len(device_id) > 255 or (any(tokens) and not matches_any_api_token(tokens, websocket_token(websocket))):
            await websocket.close(code=1008, reason="Unauthorized")
            return
        await serve_socket(hub, websocket, device_id)

    return router


async def proxy_socket(websocket, device_id, gateway_url):
    """Keep existing API-hosted client URLs working; own no device state here."""
    parsed = urlsplit(gateway_url)
    target = urlunsplit(("wss" if parsed.scheme == "https" else "ws", parsed.netloc,
                         parsed.path.rstrip("/") + "/api/replay-bridge/ws", urlencode({"device_id": device_id}), ""))
    protocols = [value.strip() for value in websocket.headers.get("sec-websocket-protocol", "").split(",") if value.strip()]
    tasks = []
    try:
        async with connect(target, additional_headers={"x-lyra-token": websocket_token(websocket)},
                           subprotocols=protocols or None, proxy=None, max_size=1024*1024,
                           max_queue=16, open_timeout=5, close_timeout=2) as upstream:
            await websocket.accept(subprotocol=upstream.subprotocol)

            async def outbound():
                while True:
                    packet = await websocket.receive()
                    if packet["type"] == "websocket.disconnect":
                        return
                    await upstream.send(packet.get("text") if packet.get("text") is not None else packet["bytes"])

            async def inbound():
                async for packet in upstream:
                    if isinstance(packet, str):
                        await websocket.send_text(packet)
                    else:
                        await websocket.send_bytes(packet)

            tasks = [asyncio.create_task(outbound()), asyncio.create_task(inbound())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                task.result()
    except (ConnectionClosed, WebSocketDisconnect, OSError, TimeoutError, InvalidHandshake):
        pass
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await websocket.close(code=1013, reason="Replay Bridge gateway disconnected")
        except RuntimeError:
            pass
