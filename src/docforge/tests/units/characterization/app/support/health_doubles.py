# ====== Code Summary ======
# Test doubles for characterizing CollectionHealthService without a database or a provider:
#   - ``ProbeAnswer`` names how every provider answers the reachability probe (a status, or an httpx
#     transport exception whose text carries an internal URL with credentials, as a real one may);
#   - ``ProbingProviders.install`` routes every httpx.AsyncClient of the test to a stand-in whose
#     ``get`` answers that way and records each probed URL;
#   - ``FakeHealthDatabase`` answers the four reads the service makes (collection row, vector count,
#     last successful ingest, failed documents) from fixed values, and keeps the probe record the
#     service writes on the row (as the real conditional write does while the blobs are unchanged).
# Test support only: no production file is touched.

# ====== Standard Library Imports ======
import uuid
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace

# ====== Third-Party Library Imports ======
import httpx
import pytest

# A transport error text echoing an internal endpoint with credentials (fake ones), the way a real
# driver message may: what the health surfaces do with it is part of the snapshot.
SENSITIVE_ERROR_TEXT = (
    "[Errno 111] Connection refused while connecting to "
    "http://svc-user:fake-password@10.20.30.40:9000/internal/health"  # gitleaks:allow
)


@dataclass(frozen=True)
class ProbeAnswer:
    """How every provider answers the probe: ``raises`` an exception, else ``status``."""

    name: str
    status: int | None = None
    raises: type[httpx.TransportError] | None = None


PROBE_ANSWERS = [
    ProbeAnswer("reachable", status=200),
    ProbeAnswer("auth_rejected", status=401),
    ProbeAnswer("refused", raises=httpx.ConnectError),
    ProbeAnswer("timeout", raises=httpx.ReadTimeout),
]


class ProbingProviders:
    """Answers every reachability probe the same way and records the probed URLs."""

    def __init__(self, answer: ProbeAnswer) -> None:
        self._answer = answer
        self.probed: list[str] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Route every httpx.AsyncClient of the test to this stand-in."""
        providers = self

        class _Client:
            def __init__(self, *args: object, **kwargs: object) -> None: ...

            async def __aenter__(self) -> "_Client":
                return self

            async def __aexit__(self, *exc: object) -> None:
                return None

            async def get(self, url: str, headers: dict | None = None) -> httpx.Response:
                providers.probed.append(url)
                request = httpx.Request("GET", url)
                if providers._answer.raises is not None:
                    raise providers._answer.raises(SENSITIVE_ERROR_TEXT, request=request)
                return httpx.Response(providers._answer.status or 200, request=request)

        monkeypatch.setattr(httpx, "AsyncClient", _Client)


class FakeHealthDatabase:
    """The ``Database`` reads CollectionHealthService.check makes, answered from fixed values."""

    def __init__(self, collection: SimpleNamespace, *, vector_count: int) -> None:
        self.collections = SimpleNamespace(
            get=self.__get,
            vector_count=self.__vector_count,
            record_health_probe=self.__record_health_probe,
        )
        self.jobs = SimpleNamespace(last_successful_ingest_at=self.__last_ingest)
        self.documents = SimpleNamespace(count_failed=self.__count_failed)
        self._collection = collection
        self._vector_count = vector_count

    async def __get(self, collection_id: uuid.UUID) -> SimpleNamespace | None:
        return self._collection if collection_id == self._collection.id else None

    async def __record_health_probe(
        self, collection_id: uuid.UUID, probe: dict, *, pipeline: dict, search: dict
    ) -> bool:
        row = self._collection
        if collection_id != row.id or (pipeline, search) != (row.pipeline, row.search):
            return False
        row.health_probe = probe
        return True

    async def __vector_count(self, collection_id: uuid.UUID) -> int:
        return self._vector_count

    async def __last_ingest(self, collection_id: uuid.UUID) -> datetime | None:
        return None

    async def __count_failed(self, collection_id: uuid.UUID) -> int:
        return 0
