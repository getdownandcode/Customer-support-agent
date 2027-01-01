import asyncio
import json
import logging
from threading import BoundedSemaphore, Event, Thread

from fastapi.responses import StreamingResponse

from app.agent.loop import run_agent
from app.api.errors import public_error
from app.db import get_session_factory
from app.schemas import ChatRequest

logger = logging.getLogger(__name__)
STREAM_SLOTS = BoundedSemaphore(4)
HEARTBEAT_SECONDS = 10


class StreamDisconnected(RuntimeError):
    pass


class ChatStreamingResponse(StreamingResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # ASGI send failures do not always close the generator themselves.
            await self.body_iterator.aclose()


def frame(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def chat_stream(body: ChatRequest, customer_id: int) -> StreamingResponse:
    async def events():
        if not STREAM_SLOTS.acquire(blocking=False):
            yield frame(
                "error",
                {
                    "status": 503,
                    "detail": "Support chat is busy. Please retry shortly.",
                    "retry_after": 5,
                },
            )
            return

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue()
        disconnected = Event()

        def emit(event: str, data: dict):
            if disconnected.is_set():
                raise StreamDisconnected()
            try:
                loop.call_soon_threadsafe(queue.put_nowait, (event, data))
            except RuntimeError as error:
                raise StreamDisconnected() from error

        def work():
            try:
                with get_session_factory().begin() as session:
                    response = run_agent(
                        customer_id,
                        body.conversation_id,
                        body.message,
                        session=session,
                        pending_action_id=body.pending_action_id,
                        progress=lambda message: emit("status", {"message": message}),
                    )
                    if disconnected.is_set():
                        raise StreamDisconnected()
                # The transaction has committed. Never stream an uncommitted action result.
                emit("result", response.model_dump(mode="json"))
            except StreamDisconnected:
                pass
            except Exception as error:
                logger.warning("Support stream unavailable (%s).", type(error).__name__)
                status, detail, retry_after = public_error(error)
                payload = {"status": status, "detail": detail}
                if retry_after is not None:
                    payload["retry_after"] = retry_after
                try:
                    emit("error", payload)
                except StreamDisconnected:
                    pass
            finally:
                STREAM_SLOTS.release()

        worker = Thread(target=work, name="quickbite-chat", daemon=True)
        try:
            worker.start()
        except RuntimeError:
            STREAM_SLOTS.release()
            yield frame("error", {"status": 503, "detail": "Support chat is busy. Please retry."})
            return

        try:
            while True:
                try:
                    event, data = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield frame(event, data)
                if event in {"result", "error"}:
                    break
        finally:
            # A blocking provider request can finish later; it must not commit after disconnect.
            disconnected.set()

    return ChatStreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )
