"""Server-side WebSocket relay for CoinMarketCap DEX on-chain streams."""

from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import urlparse
from fastapi import WebSocket, WebSocketDisconnect
import websockets

from app.config import Settings

_NETWORK_SLUG_RE = re.compile(r"^[a-z0-9-]{1,48}$")
_PAIR_ADDRESS_RE = re.compile(r"^[A-Za-z0-9._:-]{1,96}$")
_MAX_UPSTREAM_FRAME_BYTES = 65_536
_MAX_CLIENT_FRAME_BYTES = 4_096
_WS_IDLE_TIMEOUT_SECONDS = 300


def _is_origin_allowed(client_ws: WebSocket, allowed_origins: frozenset[str]) -> bool:
    """Validate WebSocket Origin header against explicit allowlist or same-host netloc."""
    origin = client_ws.headers.get("origin")
    if origin is None or not origin.strip():
        return True

    origin_clean = origin.strip().lower().rstrip("/")
    parsed = urlparse(origin_clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False

    if allowed_origins:
        return origin_clean in allowed_origins or parsed.netloc in allowed_origins

    host_header = client_ws.headers.get("host", "").strip().lower()
    return bool(host_header and parsed.netloc == host_header)


async def relay_dex_stream(
    client_ws: WebSocket,
    settings: Settings,
    network_slug: str,
    pair_address: str,
    allowed_origins: frozenset[str] | None = None,
) -> None:
    """Authenticate to CMC DEX WebSocket server-side and relay events to browser."""
    effective_origins = (
        allowed_origins if allowed_origins is not None else settings.ws_allowed_origins
    )
    if not _is_origin_allowed(client_ws, effective_origins):
        await client_ws.close(code=1008)
        return

    await client_ws.accept()

    slug = network_slug.strip().lower()
    pair = pair_address.strip()
    if not _NETWORK_SLUG_RE.fullmatch(slug) or not _PAIR_ADDRESS_RE.fullmatch(pair):
        await client_ws.send_json(
            {"type": "error", "message": "Invalid network_slug or pair_address parameter."}
        )
        await client_ws.close(code=1008)
        return

    if not settings.is_cmc_configured:
        await client_ws.send_json(
            {"type": "error", "message": "CMC_PRO_API_KEY is not configured in .env."}
        )
        await client_ws.close(code=1008)
        return

    headers = {"X-CMC_PRO_API_KEY": settings.cmc_api_key}
    sub_msg = {
        "method": "subscribe",
        "params": [
            f"onchain@token_agg_event:{slug}:{pair}",
            f"onchain@liquidity_event:{slug}:{pair}",
        ],
    }

    try:
        async with websockets.connect(
            settings.cmc_ws_url,
            additional_headers=headers,
            open_timeout=10,
            ping_interval=20,
            ping_timeout=20,
            max_size=_MAX_UPSTREAM_FRAME_BYTES,
        ) as upstream:
            await upstream.send(json.dumps(sub_msg))
            await client_ws.send_json(
                {
                    "type": "status",
                    "message": f"Subscribed to CMC DEX stream ({slug}:{pair})",
                }
            )

            async def upstream_to_client() -> None:
                async for raw in upstream:
                    text = (
                        raw.decode("utf-8", errors="replace")
                        if isinstance(raw, (bytes, bytearray))
                        else raw
                    )
                    try:
                        parsed = json.loads(text)
                    except ValueError:
                        parsed = {"raw": text}
                    await client_ws.send_json({"type": "event", "payload": parsed})

            async def client_keepalive() -> None:
                while True:
                    msg = await asyncio.wait_for(
                        client_ws.receive_text(),
                        timeout=_WS_IDLE_TIMEOUT_SECONDS,
                    )
                    if len(msg.encode("utf-8", errors="ignore")) > _MAX_CLIENT_FRAME_BYTES:
                        await client_ws.close(code=1009)
                        return

            done, pending = await asyncio.wait(
                [
                    asyncio.create_task(upstream_to_client()),
                    asyncio.create_task(client_keepalive()),
                ],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.TimeoutError)):
                    raise exc

            try:
                await client_ws.close(code=1000)
            except Exception:
                pass

    except WebSocketDisconnect:
        return
    except Exception as exc:
        try:
            await client_ws.send_json(
                {
                    "type": "error",
                    "message": f"CMC DEX WebSocket unavailable ({type(exc).__name__}).",
                }
            )
            await client_ws.close(code=1011)
        except Exception:
            pass
