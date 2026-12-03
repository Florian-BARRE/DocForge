# ====== Code Summary ======
# The live SSE feed of one ingestion job — a DB-poll-backed Server-Sent Events generator (NO message
# bus). It polls the persisted job row + its stage-event table on a short interval and yields only
# what is NEW: each freshly-landed stage event, and a status frame whenever the status snapshot
# changes. It stops (closing the stream) as soon as the job reaches a terminal state. The generator
# takes the jobs facade as an argument (not CONTEXT) so it drives against a fake in unit tests.

# ====== Standard Library Imports ======
import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from typing import Any

# ====== Internal Project Imports ======
from shared_libs.services.db.postgresql.tables import JobStatus as JobStatusEnum

# ====== Local Project Imports ======
from .models import JobStatus
from .models_trace import JobEvent


def _frame(kind: str, payload: dict[str, Any]) -> str:
    """Render one well-formed SSE frame — ``data: {json}\\n\\n`` with the frame type inside the JSON.

    The frame type (``"status"``/``"event"``) rides under the dedicated ``frame`` key, NOT ``kind``: a
    status payload is a ``JobStatus`` which now carries its OWN ``kind`` (the job's ingest/metadata_sync
    type), so reusing ``kind`` for the envelope would clobber the job's real kind in the snapshot the
    client rebuilds from the frame. ``frame`` can never collide with a payload field.
    """
    return f"data: {json.dumps({**payload, 'frame': kind}, default=str)}\n\n"


async def stream_job_events(
    jobs: Any,
    job_id: uuid.UUID,
    *,
    poll_interval: float = 0.75,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> AsyncIterator[str]:
    """
    Yield an SSE frame stream of a job's live progress until it terminates, then close.

    Polls the persisted job row + stage-event timeline every ``poll_interval`` seconds and emits
    only the delta: each newly-landed stage event (``frame: "event"``) in order, plus a status frame
    (``frame: "status"``) whenever the status snapshot changes (so progress advances flow through). A
    final status frame always lands because a terminal status differs from the running one. The loop
    returns as soon as the job is done/failed, which ends the HTTP response.

    Args:
        jobs (Any): The jobs facade (anything exposing async ``get`` + ``list_events``) — passed in
            so tests can drive the generator against a fake.
        job_id (uuid.UUID): The job to stream.
        poll_interval (float): Seconds between polls (short — this is a poll-backed SSE, no bus).
        sleep (Callable): The awaitable sleep (injected so tests run with no real delay).

    Yields:
        str: One SSE frame per new event and per status change, terminated by the final status.
    """
    cursor_ts: datetime | None = None  # newest created_at already emitted (the delta cursor)
    last_snapshot: dict[str, Any] | None = None
    while True:
        # 1. Re-read the row — the worker owns it; a vanished job (deleted mid-stream) closes cleanly.
        job = await jobs.get(job_id)
        if job is None:
            yield _frame("status", {"job_id": str(job_id), "status": "gone"})
            return

        # 2. Emit every stage event that landed since the last poll, in execution order. The read is
        #    INCREMENTAL: ``after_created_at`` is the newest created_at already emitted, so each poll
        #    fetches only the rows inserted since — never re-reading the whole timeline every tick. The
        #    JSONB shape summaries are only ever populated at the run's END (persist_execution_tree), so
        #    the frequent mid-run polls defer them OUT of the query (lean) — they would be null anyway.
        #    On the TERMINAL iteration they DO exist and the UI renders them on node-expand, so that one
        #    poll reads them in full (a fresh terminal-job page-open has an empty cursor → replays the
        #    whole list here, so the full read on that first pass carries the summaries to the client).
        terminal = job.status.value in JobStatusEnum.terminal()
        events = await jobs.list_events(
            job_id, include_summaries=terminal, after_created_at=cursor_ts
        )
        for event in events:
            yield _frame(
                "event",
                JobEvent.from_row(event, include_summaries=terminal).model_dump(mode="json"),
            )
        # Advance the delta cursor to the newest row just emitted (monotonic — never regresses).
        if events:
            newest = max(event.created_at for event in events)
            if cursor_ts is None or newest > cursor_ts:
                cursor_ts = newest

        # 3. Emit a status frame only when the snapshot moved (status/progress/stage/error), so the
        #    stream carries progress without spamming an unchanged status every tick.
        snapshot = JobStatus.from_row(job).model_dump(mode="json")
        if snapshot != last_snapshot:
            yield _frame("status", snapshot)
            last_snapshot = snapshot

        # 4. Terminal → the final status is already out; close the stream. CANCELLED is terminal too
        #    (mark_done/mark_failed refuse to overwrite it), so a cancelled job must end the loop —
        #    the canonical set lives on the enum so this can never drift to a subset again.
        if job.status.value in JobStatusEnum.terminal():
            return
        await sleep(poll_interval)


__all__ = ["stream_job_events"]
