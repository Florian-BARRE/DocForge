# ====== Code Summary ======
# MemoryIdempotencyStore — the IdempotencyFacade's contract in memory, for driving the idempotency
# middleware in unit tests: the UNIQUE scope, the stale reclaim, and the claim clock that complete,
# renew and delete must present, each written as the SQL's WHERE clause. It can also make the next
# renewals raise (a store outage) and counts the renewals asked.

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from shared_libs.services.db.facades import IdempotencyBegin, IdempotencyRecord
from shared_libs.services.db.postgresql.tables import IdempotencyState


@dataclass(frozen=True)
class Row:
    state: IdempotencyState
    fingerprint: str
    created_at: datetime
    status: int | None = None
    body: bytes | None = None


class MemoryIdempotencyStore:
    """The IdempotencyFacade's contract, in memory: every write matches the SQL's WHERE clause."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str, str], Row] = {}
        # Renewal probes: how many renewals were asked, and how many of the next ones raise.
        self.renew_calls = 0
        self.renew_failures = 0

    @staticmethod
    def _id(actor_scope, method, path, idempotency_key) -> tuple[str, str, str, str]:
        return (actor_scope, method, path, idempotency_key)

    @staticmethod
    def _record(row: Row) -> IdempotencyRecord:
        return IdempotencyRecord(
            state=row.state,
            request_fingerprint=row.fingerprint,
            response_status=row.status,
            response_body=row.body,
            response_media_type="application/json" if row.body is not None else None,
            created_at=row.created_at,
        )

    def _owned(self, record_id, claimed_at) -> bool:
        row = self.rows.get(record_id)
        return (
            row is not None
            and row.state == IdempotencyState.in_progress
            and row.created_at == claimed_at
        )

    async def begin(self, *, request_fingerprint, expires_at, claimed_at, **scope):
        record_id = self._id(**scope)
        if record_id in self.rows:
            return IdempotencyBegin(created=False, record=self._record(self.rows[record_id]))
        row = Row(IdempotencyState.in_progress, request_fingerprint, claimed_at)
        self.rows[record_id] = row
        return IdempotencyBegin(created=True, record=self._record(row))

    async def reclaim_stale(
        self, *, request_fingerprint, expires_at, claimed_at, stale_before, **scope
    ):
        record_id = self._id(**scope)
        row = self.rows.get(record_id)
        if row is None or row.state != IdempotencyState.in_progress:
            return False
        if row.created_at >= stale_before:
            return False
        self.rows[record_id] = Row(IdempotencyState.in_progress, request_fingerprint, claimed_at)
        return True

    async def get(self, **scope):
        row = self.rows.get(self._id(**scope))
        return self._record(row) if row is not None else None

    async def renew(self, *, claimed_at, renewed_at, **scope):
        self.renew_calls += 1
        if self.renew_failures > 0:
            self.renew_failures -= 1
            raise RuntimeError("store down")
        record_id = self._id(**scope)
        if not self._owned(record_id, claimed_at):
            return False
        self.rows[record_id] = replace(self.rows[record_id], created_at=renewed_at)
        return True

    async def complete(
        self,
        *,
        response_status,
        response_body,
        response_media_type,
        completed_at,
        claimed_at,
        **scope,
    ):
        record_id = self._id(**scope)
        if not self._owned(record_id, claimed_at):
            return False
        self.rows[record_id] = replace(
            self.rows[record_id],
            state=IdempotencyState.completed,
            status=response_status,
            body=response_body,
        )
        return True

    async def delete(self, *, claimed_at, **scope):
        record_id = self._id(**scope)
        if self._owned(record_id, claimed_at):
            del self.rows[record_id]

    def age(self, seconds: float) -> None:
        """Push every claim clock into the past, as if the owners had stopped renewing them."""
        for record_id, row in self.rows.items():
            self.rows[record_id] = replace(
                row, created_at=row.created_at - timedelta(seconds=seconds)
            )


__all__ = ["MemoryIdempotencyStore", "Row"]
