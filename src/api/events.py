"""Server-Sent Events: tail the ledger by sequence number.

Event ids are "<generation>:<seq>". A resume id from an older generation (the
network was reset) replays from the start, after a `reset` event.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from src.api.runtime import Runtime
from src.core.models import LedgerEntry

POLL_SECONDS = 0.25
HEARTBEAT_SECONDS = 10.0
BATCH_SIZE = 200


def parse_event_id(event_id: str | None, generation: str) -> int | None:
    """The sequence number to resume after, or None if the id cannot be used."""
    owner, _, seq = (event_id or "").partition(":")
    return int(seq) if owner == generation and seq.isdigit() else None


def _read(runtime: Runtime, after_seq: int) -> tuple[str, int, list[LedgerEntry]]:
    with runtime.use() as net:
        head = net.ledger.head()
        entries = net.ledger.entries(after_seq=after_seq, limit=BATCH_SIZE)
        return runtime.generation, head.seq if head else 0, entries


async def ledger_stream(
    runtime: Runtime, request: Request, after_seq: int, max_events: int | None
) -> AsyncIterator[str]:
    """Yield ledger entries as they appear. With `max_events`, stop once that many
    were sent or the stream has caught up, so the request always finishes."""
    generation = runtime.generation
    last_id = request.headers.get("last-event-id")
    if last_id:
        resumed = parse_event_id(last_id, generation)
        after_seq = resumed if resumed is not None else 0
    sent = 0
    quiet = 0.0
    yield "retry: 2000\n\n"
    while not runtime.closing and not await request.is_disconnected():
        current, head_seq, entries = await run_in_threadpool(_read, runtime, after_seq)
        if current != generation or after_seq > head_seq:
            generation, after_seq = current, 0
            yield "event: reset\ndata: {}\n\n"
            continue
        for entry in entries:
            after_seq = entry.seq
            sent += 1
            quiet = 0.0
            yield f"id: {generation}:{entry.seq}\ndata: {entry.model_dump_json()}\n\n"
            if max_events is not None and sent >= max_events:
                return
        if entries:
            continue
        if max_events is not None:
            return
        await asyncio.sleep(POLL_SECONDS)
        quiet += POLL_SECONDS
        if quiet >= HEARTBEAT_SECONDS:
            quiet = 0.0
            yield ": heartbeat\n\n"
