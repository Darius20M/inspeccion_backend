import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from logging import getLogger
from uuid import UUID

import psycopg
from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import dependencies
from app.core.config import get_settings
from app.roles.evaluator import service
from app.roles.evaluator.schemas import Position
from app.roles.socket_tickets import SocketScope, consume_ticket


class RealtimeHub:
    """Bounded wake-ups; PostgreSQL snapshots are authoritative, including on reconnect."""
    def __init__(self):
        self.events: dict[asyncio.Event, UUID] = {}

    def publish(self, user_id: UUID | None = None):
        for event, owner in tuple(self.events.items()):
            if user_id is None or owner == user_id:
                event.set()

    @asynccontextmanager
    async def subscribe(self, user_id: UUID):
        if sum(owner == user_id for owner in self.events.values()) >= 3:
            raise HTTPException(429, detail={"code": "REALTIME_CONNECTION_LIMIT"})
        event = asyncio.Event()
        self.events[event] = user_id
        try:
            yield event
        finally:
            self.events.pop(event, None)

    async def listen(self):
        while True:
            connection = None
            try:
                url = dependencies.get_engine().url
                options = {**url.translate_connect_args(username="user", database="dbname"), **dict(url.query)}
                # LISTEN needs a session connection; a transaction-pooler cannot retain its subscription.
                options["host"] = options["host"].replace("-pooler.", ".")
                connection = await psycopg.AsyncConnection.connect(**options, autocommit=True, connect_timeout=3)
                await connection.execute("LISTEN evaluator_realtime")
                self.publish()  # Reconcile anything committed while the listener was disconnected.
                async for _ in connection.notifies():
                    self.publish()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                getLogger(__name__).warning("Realtime listener reconnecting (%s)", type(error).__name__)
                self.publish()
                await asyncio.sleep(5)
            finally:
                if connection is not None:
                    await connection.close()


async def send(websocket: WebSocket, data: dict):
    async with asyncio.timeout(10):
        await websocket.send_json(data)


SnapshotLoader = Callable[[AsyncSession, UUID, UUID], Awaitable[dict]]
Heartbeat = Callable[[AsyncSession, UUID, UUID, dict], Awaitable[None]]


async def serve_realtime(websocket: WebSocket, scope: SocketScope, load_snapshot: SnapshotLoader,
                         heartbeat: Heartbeat | None = None):
    origin = websocket.headers.get("origin")
    host = websocket.headers.get("host", "")
    same_origin = origin in {f"https://{host}", f"http://{host}"}
    if origin and not same_origin and origin not in get_settings().auth_allowed_origins:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    tasks = []
    try:
        async with asyncio.timeout(10):
            frame = await websocket.receive_text()
        if len(frame) > 1024:
            raise ValueError("Authentication frame too large")
        data = json.loads(frame)
        if not isinstance(data, dict) or set(data) != {"type", "ticket"} or data["type"] != "authenticate" or not isinstance(data["ticket"], str):
            raise ValueError("Invalid authentication frame")
        async with AsyncSession(dependencies.get_engine(), expire_on_commit=False) as db, db.begin():
            user_id, session_id = await consume_ticket(db, data["ticket"], scope)
        hub: RealtimeHub = websocket.app.state.evaluator_hub

        async def receive():
            while True:
                frame = await websocket.receive_text()
                if heartbeat is None or len(frame) > 2048:
                    raise ValueError("Unexpected frame")
                message = json.loads(frame)
                async with AsyncSession(dependencies.get_engine(), expire_on_commit=False) as db, db.begin():
                    await heartbeat(db, user_id, session_id, message)
                hub.publish(user_id)

        async def snapshots():
            previous = None
            async with hub.subscribe(user_id) as event:
                while True:
                    event.clear()
                    async with AsyncSession(dependencies.get_engine(), expire_on_commit=False) as db:
                        payload = await load_snapshot(db, user_id, session_id)
                    fingerprint = json.dumps({k: v for k, v in payload.items() if k != "server_time"}, sort_keys=True)
                    if previous != fingerprint:
                        await send(websocket, payload)
                        previous = fingerprint
                    # Reconcile expiry, revocation, missed wake-ups and listener outages without holding a transaction.
                    with suppress(TimeoutError):
                        await asyncio.wait_for(event.wait(), timeout=get_settings().realtime_snapshot_seconds)

        tasks = [asyncio.create_task(receive()), asyncio.create_task(snapshots())]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except HTTPException as error:
        with suppress(RuntimeError, WebSocketDisconnect):
            await send(websocket, {"type": "error", "code": error.detail.get("code", "REALTIME_UNAVAILABLE")})
            await websocket.close(code=4401 if error.status_code == 401 else 4403 if error.status_code == 403 else 4409)
    except (ValueError, TypeError, ValidationError, TimeoutError):
        with suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close(code=1008)
    except Exception as error:
        getLogger(__name__).warning("Realtime connection interrupted (%s)", type(error).__name__)
        with suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close(code=1013)
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            with suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, return_exceptions=True)


async def evaluator_snapshot(db: AsyncSession, user_id: UUID, session_id: UUID) -> dict:
    return (await service.snapshot(db, user_id, session_id)).model_dump(mode="json")


async def evaluator_heartbeat(db: AsyncSession, user_id: UUID, session_id: UUID, message: dict) -> None:
    if not isinstance(message, dict) or message.get("type") != "ping" or set(message) - {"type", "search_id", "position"}:
        raise ValueError("Invalid heartbeat")
    await service.authorize_session(db, user_id, session_id)
    if message.get("search_id"):
        position = Position.model_validate(message["position"]) if message.get("position") is not None else None
        await service.touch(db, user_id, session_id, UUID(message["search_id"]), position)


async def serve(websocket: WebSocket):
    await serve_realtime(websocket, "evaluator", evaluator_snapshot, evaluator_heartbeat)
