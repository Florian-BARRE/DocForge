# ====== Code Summary ======
# The engine's run suspension (RunSuspended): a node that cannot go on before a known instant stops
# the WHOLE run instead of failing. Proves the signal is never recorded as a failure (no OnFailure
# edge, no SKIP policy, no FAILED record), leaves FlowEngine.execute stamped with the root stage it
# stopped in (also from inside a sub-group or a ForEach item), survives the run timeout, and that a
# ForEach cancels its other items and resumes at the latest instant when several items suspended.
# The resume is a fresh run: a cacheable stage finished before the suspension is served from cache.

# ====== Standard Library Imports ======
import asyncio
from datetime import UTC, datetime, timedelta

# ====== Third-Party Library Imports ======
import pytest

# ====== Internal Project Imports ======
from shared_libs.pipelines.base import (
    ActionNode,
    ErrorPolicy,
    ForEach,
    FromGroupInput,
    FromNode,
    Group,
    NodeOutput,
    OnFailure,
    OnSuccess,
    RunSuspended,
    Transition,
)
from shared_libs.pipelines.base.quota import QuotaWaitReason
from shared_libs.pipelines.engine import ProgressEvent

# ====== Local Project Imports ======
from .conftest import Cfg, Consumer, Doc, DocIn, DocOut, Empty, Producer
from .test_cache_seam import CountingCacheableProducer, InMemoryHook

_RESUME_AT = datetime(2026, 12, 5, 4, 0, tzinfo=UTC)


class Suspender(ActionNode):
    """A node whose provider quota is exhausted: it suspends the run (optionally after a delay)."""

    KIND = "test_suspension_suspender"
    NAME = "Su"
    SUMMARY = "s"
    Config = Cfg
    Consumes = Empty
    Produces = DocOut
    ERROR_POLICY = ErrorPolicy.SKIP

    async def run(self, data: Empty) -> DocOut:
        raise RunSuspended(QuotaWaitReason.PROVIDER_QUOTA, _RESUME_AT, {"model": "m"})


class DocsOut(NodeOutput):
    docs: list[Doc]


class Lister(ActionNode):
    """Produces the list a ForEach iterates over, one Doc per label."""

    KIND = "test_suspension_lister"
    NAME = "L"
    SUMMARY = "s"
    Config = Cfg
    Consumes = Empty
    Produces = DocsOut

    def __init__(self, id: str, config: Cfg, labels: list[str]) -> None:
        super().__init__(id, config)
        self._labels = labels

    async def run(self, data: Empty) -> DocsOut:
        return DocsOut(docs=[Doc(text=label) for label in self._labels])


class ItemWorker(ActionNode):
    """A ForEach body: ``wait:<hours>`` suspends, ``block`` never ends until cancelled, else echoes."""

    KIND = "test_suspension_item"
    NAME = "I"
    SUMMARY = "s"
    Config = Cfg
    Consumes = DocIn
    Produces = DocOut

    def __init__(self, id: str, config: Cfg) -> None:
        super().__init__(id, config)
        self.cancelled = 0
        self.signal = asyncio.Event()

    async def run(self, data: DocIn) -> DocOut:
        label = data.doc.text
        if label == "signal-then-wait":
            # Wake the sibling that aborts, then suspend: this item's suspension escapes FIRST.
            self.signal.set()
            raise RunSuspended(QuotaWaitReason.PROVIDER_QUOTA, _RESUME_AT)
        if label.startswith("wait:"):
            # Let the blocking siblings start first, so the cancel has something to stop.
            await asyncio.sleep(0.01)
            hours = int(label.split(":")[1])
            raise RunSuspended(QuotaWaitReason.PROVIDER_QUOTA, _RESUME_AT + timedelta(hours=hours))
        if label == "block":
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        return DocOut(doc=Doc(text=label))


def _sequence(*nodes: ActionNode | Group | ForEach, bindings: dict | None = None) -> Group:
    """A root group running ``nodes`` in order (OnSuccess edges)."""
    transitions = [
        Transition(from_node_id=a.id, to_node_id=b.id, condition=OnSuccess())
        for a, b in zip(nodes, nodes[1:], strict=False)
    ]
    return Group(id="g", children=list(nodes), transitions=transitions, bindings=bindings or {})


def _foreach(labels: list[str], max_concurrency: int = 4) -> tuple[Group, ItemWorker]:
    """A root graph: a lister feeding a ForEach whose body is one ItemWorker."""
    worker = ItemWorker(id="w", config=Cfg())
    body = Group(
        id="body", children=[worker], bindings={"w": {"doc": FromGroupInput(field_name="doc")}}
    )
    loop = ForEach(
        id="each",
        body=body,
        over=FromNode(node_id="list", field_name="docs"),
        item_field="doc",
        max_concurrency=max_concurrency,
    )
    return _sequence(Lister(id="list", config=Cfg(), labels=labels), loop), worker


# ---------------------- The signal itself ---------------------- #
def test_a_naive_resume_time_is_refused() -> None:
    """A resume time without a zone would depend on the worker's clock zone: refused at once."""
    with pytest.raises(ValueError, match="timezone-aware"):
        RunSuspended(QuotaWaitReason.PROVIDER_QUOTA, datetime(2026, 12, 5, 4, 0))


def test_the_stage_set_by_the_raiser_is_kept_and_latest_picks_the_last_resume() -> None:
    """``in_stage`` fills only a missing stage; ``latest`` keeps the signal that resumes last."""
    early = RunSuspended(QuotaWaitReason.PROVIDER_QUOTA, _RESUME_AT, stage="inner")
    late = RunSuspended(QuotaWaitReason.SCHEDULE_WINDOW, _RESUME_AT + timedelta(hours=1))

    assert early.in_stage("outer").stage == "inner"
    assert RunSuspended.latest([early, late]) is late
    with pytest.raises(ValueError):
        RunSuspended.latest([])


@pytest.mark.parametrize(
    "scope",
    [
        {"endpoint": "https://user:secret@llm.example/v1"},  # gitleaks:allow (a fake credential)
        {"error": "RateLimitError: Error code: 429 - quota exceeded for org-123"},
        {"Model": "m"},
        {f"k{index}": "v" for index in range(9)},
    ],
    ids=["url", "exception-text", "key-shape", "too-many"],
)
def test_a_scope_that_is_not_a_few_short_codes_is_refused(scope: dict) -> None:
    """The scope is stored and served: a URL, a provider text or a bulk payload never gets in."""
    with pytest.raises(ValueError) as refused:
        RunSuspended(QuotaWaitReason.PROVIDER_QUOTA, _RESUME_AT, scope)

    assert "secret" not in str(refused.value) and "429" not in str(refused.value)


def test_a_scope_of_names_is_kept() -> None:
    """A profile, a model with its organisation and a window are short codes: kept as given."""
    scope = {"profile": "albert", "model": "google/gemma-4-31B-it", "window": "day"}

    assert RunSuspended(QuotaWaitReason.PROVIDER_QUOTA, _RESUME_AT, scope).scope == scope


# ---------------------- Root and nested stages ---------------------- #
def test_a_suspension_leaves_the_run_stamped_with_its_stage_and_is_never_recovered(engine) -> None:
    """No OnFailure edge, no SKIP policy, no recorded failure: the run itself stops."""
    fallback = Producer(id="fallback", config=Cfg())
    group = Group(
        id="g",
        children=[
            Producer(id="first", config=Cfg()),
            Suspender(id="quota", config=Cfg()),
            fallback,
        ],
        transitions=[
            Transition(from_node_id="first", to_node_id="quota", condition=OnSuccess()),
            Transition(from_node_id="quota", to_node_id="fallback", condition=OnFailure()),
        ],
    )
    events: list[ProgressEvent] = []

    async def record(event: ProgressEvent) -> None:
        events.append(event)

    with pytest.raises(RunSuspended) as caught:
        asyncio.run(engine.execute(group, {}, progress_callback=record))

    assert caught.value.stage == "quota"
    assert caught.value.reason is QuotaWaitReason.PROVIDER_QUOTA
    assert caught.value.resume_at == _RESUME_AT and caught.value.scope == {"model": "m"}
    # The fallback never ran: its START never fired.
    assert "fallback" not in {event.node_id for event in events}


def test_a_suspension_inside_a_sub_group_is_stamped_with_the_root_stage(engine) -> None:
    """The stage is the ROOT child the run stopped in (the job's stage), not the nested node."""
    inner = Group(id="enrich", children=[Suspender(id="quota", config=Cfg())])

    with pytest.raises(RunSuspended) as caught:
        asyncio.run(engine.execute(_sequence(Producer(id="first", config=Cfg()), inner), {}))

    assert caught.value.stage == "enrich"


def test_a_suspension_is_not_turned_into_a_timeout(engine) -> None:
    """Under the run's wall-clock cap the signal still leaves execute unchanged."""
    with pytest.raises(RunSuspended):
        asyncio.run(engine.execute(_sequence(Suspender(id="quota", config=Cfg())), {}, 30.0))


# ---------------------- ForEach ---------------------- #
def test_a_suspended_item_cancels_the_other_items(engine) -> None:
    """The running siblings are cancelled, never left running unobserved, and the foreach suspends."""
    group, worker = _foreach(["block", "block", "wait:1"])

    async def run_and_count() -> int:
        # Counted when execute raises, before asyncio.run would cancel any leftover task itself.
        with pytest.raises(RunSuspended) as raised:
            await engine.execute(group, {})
        assert raised.value.stage == "each"
        assert raised.value.resume_at == _RESUME_AT + timedelta(hours=1)
        return worker.cancelled

    assert asyncio.run(run_and_count()) == 2


def test_another_abort_wins_over_a_suspension_that_escaped_first(engine) -> None:
    """An item suspends, then a sibling's progress callback aborts: the abort goes up, not the wait."""
    group, worker = _foreach(["signal-then-wait", "x"])
    starts = {"w": 0}

    class Abort(Exception):
        pass

    async def abort_second_item(event: ProgressEvent) -> None:
        if event.phase == "start" and event.node_id == "w":
            starts["w"] += 1
            if starts["w"] == 2:
                await worker.signal.wait()
                raise Abort("cancelled at a stage boundary")

    with pytest.raises(Abort):
        asyncio.run(engine.execute(group, {}, progress_callback=abort_second_item))


def test_items_suspended_together_resume_at_the_latest_instant(engine) -> None:
    """Two items refused with different resets: resuming at the earlier one would be refused again."""
    group, _ = _foreach(["wait:1", "wait:5", "wait:2"])

    with pytest.raises(RunSuspended) as caught:
        asyncio.run(engine.execute(group, {}))

    assert caught.value.resume_at == _RESUME_AT + timedelta(hours=5)


def test_a_foreach_without_a_suspension_still_collects_in_order(engine) -> None:
    """The gather the suspension added keeps item order and the ordinary result."""
    group, _ = _foreach(["a", "b", "c"], max_concurrency=2)

    output, record = asyncio.run(engine.execute(group, {}))

    assert [doc.text for doc in output.items] == ["a", "b", "c"]
    assert record.status == "success"


# ---------------------- Resume ---------------------- #
def test_a_resumed_run_serves_the_stage_finished_before_the_suspension_from_cache(engine) -> None:
    """The resume re-walks the graph: the cacheable stage stored before the wait is not run again."""
    hook = InMemoryHook()
    bindings = {"c": {"doc": FromNode(node_id="p", field_name="doc")}}
    parse = CountingCacheableProducer(id="p", config=Cfg())

    with pytest.raises(RunSuspended):
        asyncio.run(
            engine.execute(_sequence(parse, Suspender(id="c", config=Cfg())), {}, cache_hook=hook)
        )
    resumed_parse = CountingCacheableProducer(id="p", config=Cfg())
    output, _ = asyncio.run(
        engine.execute(
            _sequence(resumed_parse, Consumer(id="c", config=Cfg()), bindings=bindings),
            {},
            cache_hook=hook,
        )
    )

    assert parse.run_count == 1 and resumed_parse.run_count == 0
    assert output.doc.text == "parsed -> C"
