# ====== Code Summary ======
# The shared parse memory limit frees IDLE parse children before it kills the parse that needs room.
#
# - ``ParseRssWatchdog.wait`` asks the pool to release its idle children past the limit, samples
#   again, and reports "rss" only when nothing idle is left (fake pipe + fake readings, no process);
# - the pool never stops a peer that is parsing: with two parses at once, the one over the limit is
#   the one killed and the busy peer completes (real forked children, scripted RSS readings).
# The golden case (an idle peer stopped, the parse completes) is in test_parser_rss_watchdog.

import asyncio
import os

import pytest

from shared_libs.pipelines.base import NodeConfig
from shared_libs.pipelines.ingest.nodes.parse.parser.docling_base.subprocess import (
    DoclingSubprocessPool,
    ParseMemoryExceededError,
)
from shared_libs.pipelines.ingest.nodes.parse.parser.docling_base.subprocess.rss_watchdog import (
    ParseRssWatchdog,
)
from shared_libs.public_models import DocumentIR

_MIB = 1024 * 1024


# ==================== ParseRssWatchdog.wait (no process) ====================


class _NeverReplies:
    """A pipe whose reply never comes (the watchdog decides alone)."""

    def poll(self, _timeout: float) -> bool:
        return False


def test_watchdog_releases_the_idle_peers_before_killing_the_parse() -> None:
    """600 MiB idle peer + 100 MiB parse > 512 MiB: the peer is released, the parse goes on."""
    peers = [2]
    readings = {1: 100 * _MIB, 2: 600 * _MIB}

    def release() -> bool:
        peers.clear()  # the pool killed it: it no longer counts
        return True

    replies = iter([False, False, True])

    class _RepliesAfterRelease:
        def poll(self, _timeout: float) -> bool:
            return next(replies)

    watchdog = ParseRssWatchdog(poll_seconds=0, rss_reader=readings.__getitem__)
    outcome = watchdog.wait(
        _RepliesAfterRelease(),
        pid=1,
        timeout=60,
        rss_limit_mb=512,
        peers=lambda: list(peers),
        release_idle=release,
    )
    # The peak restarts after the release: the freed 600 MiB is not this parse's.
    assert (outcome.kind, outcome.peak_rss_mb) == ("reply", 100)
    assert peers == []


def test_watchdog_kills_the_parse_when_no_idle_peer_is_left() -> None:
    """The peer is busy (nothing to release): the parse over the limit is the one reported."""
    calls: list[int] = []

    def release() -> bool:
        calls.append(1)
        return False

    readings = {1: 300 * _MIB, 2: 300 * _MIB}
    watchdog = ParseRssWatchdog(poll_seconds=0, rss_reader=readings.__getitem__)
    outcome = watchdog.wait(
        _NeverReplies(),
        pid=1,
        timeout=60,
        rss_limit_mb=512,
        peers=lambda: [2],
        release_idle=release,
    )
    assert (outcome.kind, outcome.peak_rss_mb, outcome.peer_rss_mb) == ("rss", 600, 300)
    assert calls == [1]


def test_watchdog_alone_over_the_limit_never_asks_to_release() -> None:
    """No peer memory: releasing could free nothing, so the parse is killed at once."""

    def release() -> bool:
        raise AssertionError("nothing to release when this parse alone crosses the limit")

    watchdog = ParseRssWatchdog(poll_seconds=0, rss_reader=lambda _pid: 900 * _MIB)
    outcome = watchdog.wait(
        _NeverReplies(), pid=1, timeout=60, rss_limit_mb=512, release_idle=release
    )
    assert outcome.kind == "rss"


# ==================== the pool never stops a busy peer (real forked children) ====================


class IdleFakeConfig(NodeConfig):
    """How long the fake convert sleeps."""

    sleep_s: float = 0.0


class IdleFakeNode:
    """Module-level stand-in for a Docling parser so the forked child can import it by qualname."""

    Config = IdleFakeConfig

    def __init__(self, id: str, config: IdleFakeConfig) -> None:
        self.id = id
        self.config = config

    def _convert_to_ir(self, content: bytes, suffix: str, source_hash: str) -> DocumentIR:
        import time

        time.sleep(self.config.sleep_s)
        return DocumentIR(doc_id=source_hash, source_hash=source_hash)


class IdleFakeNodeB(IdleFakeNode):
    """A second parser class: its own pool key, so its own child."""


async def _parse(
    pool: DoclingSubprocessPool, node_class: type, sleep_s: float, rss_limit_mb: int
) -> DocumentIR:
    return await pool.parse(
        node_class=node_class,
        config=IdleFakeConfig(sleep_s=sleep_s),
        content=b"%PDF-1.4 fake",
        suffix=".pdf",
        source_hash=node_class.__name__,
        timeout_seconds=30.0,
        memory_mb=0,
        rss_limit_mb=rss_limit_mb,
    )


@pytest.mark.skipif(not hasattr(os, "fork"), reason="parse subprocess is fork-based (POSIX)")
async def test_a_busy_peer_is_never_stopped_the_parse_over_the_limit_is() -> None:
    """A parses (no limit of its own), B crosses 512 MiB with A's 600: B is killed, A completes."""
    pool = DoclingSubprocessPool()
    pool._watchdog = ParseRssWatchdog(poll_seconds=0.05, rss_reader=lambda _pid: 0)
    try:
        await _parse(pool, IdleFakeNode, 0.0, 0)  # warm A so its pid is known
        a_pid = pool._children[next(iter(pool._children))].proc.pid
        pool._watchdog = ParseRssWatchdog(
            poll_seconds=0.05,
            rss_reader=lambda pid: (600 if pid == a_pid else 100) * _MIB,
        )
        a_task = asyncio.create_task(_parse(pool, IdleFakeNode, 2.0, 0))
        await asyncio.sleep(0.5)  # A is busy before B starts
        with pytest.raises(ParseMemoryExceededError) as excinfo:
            await _parse(pool, IdleFakeNodeB, 30.0, 512)
        assert "600 MiB of it in another parse subprocess" in str(excinfo.value)
        assert (await a_task).source_hash == "IdleFakeNode"
    finally:
        pool.shutdown()
