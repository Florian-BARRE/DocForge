# ====== Code Summary ======
# ParseRssWatchdog — the parent-side wait for a parse child's reply, with the time cap AND a resident-
# memory watchdog folded into one loop. Instead of one blocking ``poll(timeout)``, it polls the pipe in
# short slices; between slices it sums the RSS of the child's whole process tree and reports "rss" the
# moment it crosses the limit, so the pool can SIGKILL the child BEFORE the container's cgroup
# OOM-killer reaps a process at random (possibly the worker itself). The limit is the parse
# subprocesses' SHARE of the container, so the sum also counts the pool's OTHER live children (another
# flavour or memory cap parsing at the same time, or idle with its models loaded): two parses can
# never jointly exceed it. Past the limit it first asks the pool to stop its IDLE children (their
# models only wait, and they respawn on their next document) and samples again; it reports "rss" only
# when nothing idle is left to free. It only decides — the pool owns the kill + respawn path, shared
# with the time cap.

# ====== Standard Library Imports ======
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from multiprocessing.connection import Connection
from typing import Literal

# ====== Third-Party Library Imports ======
from loggerplusplus import LoggerClass

# ====== Local Project Imports ======
from .process_tree import ProcessTreeHelpers

_MIB = 1024 * 1024

# How often the watchdog samples the child tree's RSS (and re-checks the deadline). Docling allocates
# in page/model-sized steps, so half a second catches a runaway well before it doubles.
DEFAULT_POLL_SECONDS = 0.5


@dataclass(frozen=True, slots=True)
class WatchOutcome:
    """How the wait ended: a reply is ready, the time cap fired, or the RSS limit fired."""

    kind: Literal["reply", "timeout", "rss"]
    peak_rss_mb: int = 0
    # The part of the peak held by the pool's OTHER parse children (0 when this parse ran alone).
    peer_rss_mb: int = 0


class ParseRssWatchdog(LoggerClass):
    """Waits for a parse child's reply under a wall-clock deadline and a resident-memory limit."""

    def __init__(
        self,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        rss_reader: Callable[[int], int] = ProcessTreeHelpers.rss_bytes,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        LoggerClass.__init__(self)
        self._poll_seconds = poll_seconds
        self._rss_reader = rss_reader
        self._clock = clock

    def wait(
        self,
        conn: Connection,
        pid: int,
        timeout: float,
        rss_limit_mb: int,
        peers: Callable[[], Iterable[int]] = tuple,
        release_idle: Callable[[], bool] = lambda: False,
    ) -> WatchOutcome:
        """
        Block until the child replies, the deadline passes, or the parse trees' RSS exceeds the limit.

        Args:
            conn (Connection): The parent end of the child's pipe (a request was already sent).
            pid (int): The parse child's pid (its descendants are counted too).
            timeout (float): Wall-clock cap in seconds for this parse.
            rss_limit_mb (int): Resident-memory limit in MiB for the parse trees (0 = no watchdog).
            peers (Callable[[], Iterable[int]]): The pids of the pool's OTHER live parse children,
                read at each sample (their trees count toward the same limit).
            release_idle (Callable[[], bool]): Stops the pool's idle parse children; True when it
                stopped one (the limit is then sampled again before this parse is killed).

        Returns:
            WatchOutcome: ``reply`` (recv is ready), ``timeout`` or ``rss`` (with the peak seen).
        """
        deadline = self._clock() + timeout
        peak = 0
        while True:
            # 1. Wait one slice for the reply (never past the deadline).
            remaining = deadline - self._clock()
            if remaining <= 0:
                return WatchOutcome(kind="timeout", peak_rss_mb=peak // _MIB)
            if conn.poll(min(self._poll_seconds, remaining)):
                return WatchOutcome(kind="reply", peak_rss_mb=peak // _MIB)
            # 2. No reply yet: sample this tree plus the other parse trees and fire past the limit.
            if rss_limit_mb <= 0:
                continue
            peer_rss = sum(self._rss_reader(peer) for peer in peers())
            rss = self._rss_reader(pid) + peer_rss
            peak = max(peak, rss)
            if rss > rss_limit_mb * _MIB:
                # 3. An idle child's memory is freed first: this parse is killed only when the
                #    limit is still crossed with nothing idle left to stop. The peak restarts: the
                #    memory just freed must not be blamed on this parse.
                if peer_rss > 0 and release_idle():
                    peak = 0
                    continue
                self.logger.warning(
                    f"Parse subprocess pid={pid} resident memory {rss // _MIB} MiB (other parse "
                    f"subprocesses {peer_rss // _MIB} MiB) exceeds the {rss_limit_mb} MiB limit — "
                    f"killing it"
                )
                return WatchOutcome(
                    kind="rss", peak_rss_mb=peak // _MIB, peer_rss_mb=peer_rss // _MIB
                )


__all__ = ["DEFAULT_POLL_SECONDS", "ParseRssWatchdog", "WatchOutcome"]
