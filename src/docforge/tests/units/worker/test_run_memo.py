# ====== Code Summary ======
# RunMemo + RunCacheHook — the resume memo of one job, against an in-memory artifact-cache façade and
# the REAL FlowEngine. Proves progress: the review's probe (a ForEach of 4 paid items, a quota of 2
# calls per "day", each day a fresh run as a resume does) now finishes on day 2 with 4 paid calls,
# where it paid the same 2 items every day before. Also: a run that never suspends writes nothing, the
# memo is scoped to its job and to the pipeline it ran (another job or an edited pipeline starts
# afresh), served outputs are not counted as new, the bounds hold, and a store or load error degrades
# to "nothing kept" (progress 0), never to a failed run. A hook without the memo never sees a recall.
# Housekeeping: a resume whose last memo is missing falls back to the latest earlier one, a stored
# memo drops the earlier ones, ``discard`` drops them all, and a delete error is only logged.

# ====== Standard Library Imports ======
import asyncio
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

# ====== Third-Party Library Imports ======
import pytest
from pydantic import Field
from runner.cache import RunCacheHook, RunMemo

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import (
    ActionNode,
    ForEach,
    FromGroupInput,
    FromNode,
    Group,
    NodeConfig,
    NodeInput,
    NodeOutput,
    OnSuccess,
    RunSuspended,
    Transition,
)
from shared_libs.pipelines.base.quota import QuotaWaitReason
from shared_libs.pipelines.engine import FlowEngine
from shared_libs.public_models import Artifact

_RESUME_AT = datetime(2026, 12, 5, 4, 0, tzinfo=UTC)


class Text(Artifact):
    value: str = ""


class TextsOut(NodeOutput):
    texts: list[Text] = Field(default_factory=list)


class TextIn(NodeInput):
    text: Text


class TextOut(NodeOutput):
    text: Text


class Quota:
    """A provider account: ``per_day`` paid calls, then a refusal until the next day."""

    def __init__(self, per_day: int) -> None:
        self.per_day = per_day
        self.left = per_day
        self.paid = 0

    def new_day(self) -> None:
        self.left = self.per_day


class Lister(ActionNode):
    KIND = "test_memo_lister"
    NAME = "L"
    SUMMARY = "s"
    Config = NodeConfig

    class Consumes(NodeInput):
        pass

    Produces = TextsOut

    async def run(self, data: NodeInput) -> TextsOut:
        return TextsOut(texts=[Text(value=f"item-{index}") for index in range(4)])


class PaidDescriber(ActionNode):
    """A MEMOIZE node: each run is a paid call against the shared quota."""

    KIND = "test_memo_paid"
    NAME = "P"
    SUMMARY = "s"
    Config = NodeConfig
    Consumes = TextIn
    Produces = TextOut
    MEMOIZE = True

    def __init__(self, id: str, config: NodeConfig, quota: Quota) -> None:
        super().__init__(id, config)
        self._quota = quota

    async def run(self, data: TextIn) -> TextOut:
        if self._quota.left == 0:
            raise RunSuspended(QuotaWaitReason.PROVIDER_QUOTA, _RESUME_AT)
        self._quota.left -= 1
        self._quota.paid += 1
        return TextOut(text=Text(value=f"described {data.text.value}"))


class MemoryArtifactCache:
    """An in-memory ``artifact_cache`` façade (lookup / load_bytes / store / record_hit)."""

    def __init__(self) -> None:
        self.rows: dict[str, SimpleNamespace] = {}
        self.blobs: dict[str, bytes] = {}
        self.fail_store = False
        self.fail_load = False
        self.fail_forget = False
        self.forgotten: list[str] = []

    async def lookup(self, key: str):
        return self.rows.get(key)

    async def load_bytes(self, content_hash: str) -> bytes:
        if self.fail_load:
            raise ConnectionError("object store down")
        return self.blobs[content_hash]

    async def store(self, row, data: bytes) -> None:
        if self.fail_store:
            raise ConnectionError("object store down")
        self.rows[row.cache_key] = SimpleNamespace(content_hash=row.content_hash, row=row)
        self.blobs[row.content_hash] = data

    async def record_hit(self, key: str) -> None:
        return None

    async def forget(self, keys) -> None:
        if self.fail_forget:
            raise ConnectionError("database down")
        self.forgotten.extend(keys)
        for key in keys:
            self.rows.pop(key, None)


def _graph(quota: Quota) -> Group:
    body = Group(
        id="body",
        children=[PaidDescriber(id="describe", config=NodeConfig(), quota=quota)],
        bindings={"describe": {"text": FromGroupInput(field_name="text")}},
    )
    loop = ForEach(
        id="each",
        body=body,
        over=FromNode(node_id="list", field_name="texts"),
        item_field="text",
        max_concurrency=1,
    )
    return Group(
        id="g",
        children=[Lister(id="list", config=NodeConfig()), loop],
        transitions=[Transition(from_node_id="list", to_node_id="each", condition=OnSuccess())],
    )


def _memo(cache: MemoryArtifactCache, job_id: uuid.UUID, wait_count: int, **kw) -> RunMemo:
    return RunMemo(
        SimpleNamespace(artifact_cache=cache),
        job_id=job_id,
        collection_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        blob=kw.pop("blob", {"nodes": [{"id": "each"}]}),
        wait_count=wait_count,
        **kw,
    )


async def _run_one_day(cache, quota, job_id, wait_count, **kw) -> tuple[bool, int]:
    """One run of the job (a fresh run, as a resume is): (finished, new outputs kept)."""
    memo = _memo(cache, job_id, wait_count, **kw)
    await memo.load()
    try:
        await FlowEngine().execute(_graph(quota), {}, cache_hook=RunCacheHook(None, memo))
    except RunSuspended:
        return False, await memo.flush()
    return True, memo.fresh


def test_the_probe_of_the_review_now_finishes_on_day_two() -> None:
    """4 paid items, 2 calls a day: day 1 keeps 2, day 2 is served them and pays the last 2."""
    cache, quota, job_id = MemoryArtifactCache(), Quota(per_day=2), uuid.uuid4()

    async def scenario() -> list[tuple[bool, int, int]]:
        days = []
        for day in range(1, 6):
            finished, kept = await _run_one_day(cache, quota, job_id, wait_count=day - 1)
            days.append((finished, kept, quota.paid))
            if finished:
                break
            quota.new_day()
        return days

    assert asyncio.run(scenario()) == [(False, 2, 2), (True, 2, 4)]


def test_a_run_that_never_suspends_writes_nothing() -> None:
    cache, quota = MemoryArtifactCache(), Quota(per_day=10)

    finished, _ = asyncio.run(_run_one_day(cache, quota, uuid.uuid4(), wait_count=0))

    assert finished and cache.rows == {}


def test_the_memo_is_scoped_to_its_job_and_to_the_pipeline_it_ran() -> None:
    """Another job, or the same job after its pipeline changed, pays again: nothing crosses."""
    cache, job_id = MemoryArtifactCache(), uuid.uuid4()
    asyncio.run(_run_one_day(cache, Quota(per_day=2), job_id, wait_count=0))

    edited = {"nodes": [{"id": "each", "config": {"prompt": "changed"}}]}

    assert asyncio.run(_memo(cache, job_id, wait_count=1).load()) == 2
    assert asyncio.run(_memo(cache, uuid.uuid4(), wait_count=1).load()) == 0
    assert asyncio.run(_memo(cache, job_id, wait_count=1, blob=edited).load()) == 0


def test_served_outputs_are_not_new_and_a_stalled_run_keeps_nothing_new() -> None:
    """Day 2 with no quota at all: everything kept is served, nothing new — progress 0."""
    cache, job_id = MemoryArtifactCache(), uuid.uuid4()
    asyncio.run(_run_one_day(cache, Quota(per_day=2), job_id, wait_count=0))

    finished, kept = asyncio.run(_run_one_day(cache, Quota(per_day=0), job_id, wait_count=1))

    assert (finished, kept) == (False, 0)


def test_the_bounds_hold_and_a_full_memo_keeps_what_fits() -> None:
    cache, job_id = MemoryArtifactCache(), uuid.uuid4()

    finished, kept = asyncio.run(
        _run_one_day(cache, Quota(per_day=3), job_id, wait_count=0, max_entries=1)
    )

    assert (finished, kept) == (False, 1)


@pytest.mark.parametrize("failing", ["store", "load"])
def test_a_store_or_load_error_degrades_to_nothing_kept(failing: str) -> None:
    cache, job_id = MemoryArtifactCache(), uuid.uuid4()
    cache.fail_store = failing == "store"
    _, kept = asyncio.run(_run_one_day(cache, Quota(per_day=2), job_id, wait_count=0))
    cache.fail_load = failing == "load"

    loaded = asyncio.run(_memo(cache, job_id, wait_count=1).load())

    assert kept == (0 if failing == "store" else 2)
    assert loaded == 0


def test_a_hook_without_the_memo_never_sees_a_recall() -> None:
    """The memo seam fires only for a hook that implements it: a plain stage hook is untouched."""

    class StageOnly:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def before(self, node_id, resolved_input):
            self.calls.append(node_id)
            return None

        async def after(self, node_id, resolved_input, output) -> None:
            self.calls.append(node_id)

    hook, quota = StageOnly(), Quota(per_day=10)

    asyncio.run(FlowEngine().execute(_graph(quota), {}, cache_hook=hook))

    assert hook.calls == [] and quota.paid == 4


def test_a_missing_last_memo_falls_back_to_the_latest_earlier_one() -> None:
    """The wait-2 memo is gone (evicted, or its write failed): the resume is served wait 1's."""
    cache, job_id = MemoryArtifactCache(), uuid.uuid4()
    asyncio.run(_run_one_day(cache, Quota(per_day=2), job_id, wait_count=0))
    quota = Quota(per_day=2)

    finished, kept = asyncio.run(_run_one_day(cache, quota, job_id, wait_count=2))

    assert (finished, kept, quota.paid) == (True, 2, 2)


def test_a_stored_memo_drops_the_earlier_ones_and_discard_drops_the_last() -> None:
    cache, job_id = MemoryArtifactCache(), uuid.uuid4()
    asyncio.run(_run_one_day(cache, Quota(per_day=1), job_id, wait_count=0))
    first = set(cache.rows)

    asyncio.run(_run_one_day(cache, Quota(per_day=1), job_id, wait_count=1))

    assert len(cache.rows) == 1 and not first & set(cache.rows)
    asyncio.run(_memo(cache, job_id, wait_count=2).discard())
    assert cache.rows == {}


def test_a_delete_error_is_only_logged() -> None:
    cache, job_id = MemoryArtifactCache(), uuid.uuid4()
    asyncio.run(_run_one_day(cache, Quota(per_day=1), job_id, wait_count=0))
    cache.fail_forget = True

    _, kept = asyncio.run(_run_one_day(cache, Quota(per_day=1), job_id, wait_count=1))
    asyncio.run(_memo(cache, job_id, wait_count=2).discard())

    assert kept == 1 and len(cache.rows) == 2
