# ====== Code Summary ======
# A scripted fake of the DocForge routes the fusion comparison calls (httpx.MockTransport handler),
# shared by the benchmark's logic tests and its app-contract tests. Its rankings are invented to
# exercise the scoring, never quoted as results: gold first under rerank, a decoy from another file
# (carrying the evidence text) first otherwise, one query that always fails, and a /metrics histogram
# that records one branch observation per search served. It records every request body it receives.

# ====== Standard Library Imports ======
import json

# ====== Third-Party Library Imports ======
import httpx

# ====== Local Project Imports ======
from tests.rag_eval.fusion_corpus import FusionCorpus

FAILING = FusionCorpus.queries[1].question
_METRIC = "docforge_search_branch_contribution_ratio"


class FakeApi:
    """The routes the benchmark calls, with scripted rankings; records every request body."""

    def __init__(self, rerank_works: bool = True, upload_fails: bool = False) -> None:
        self.created: dict = {}
        self.deleted: list[str] = []
        self.listed = False
        self.patched: dict = {}
        self.uploads: list[str] = []
        self.searches: list[dict] = []
        self._rerank_works = rerank_works
        self._upload_fails = upload_fails

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = (
            json.loads(request.content)
            if request.headers.get("content-type") == "application/json"
            else None
        )
        if path == "/metrics":
            return httpx.Response(200, text=self.__metrics())
        if path == "/api/v1/pipelines/ingest":
            return httpx.Response(200, json={"blob": {"nodes": [{"id": "embed", "config": {}}]}})
        if path == "/api/v1/pipelines/ingest/stages/apply":
            return httpx.Response(200, json={"blob": body["blob"], "build_error": None})
        if path == "/api/v1/collections" and method == "POST":
            self.created = body
            return httpx.Response(201, json={"id": "c1"})
        if path == "/api/v1/collections/c1" and method == "GET":
            retrieve = {"id": "retrieve", "family": "retrieve", "kind": "hybrid"}
            return httpx.Response(200, json={"search": {"nodes": [retrieve]}})
        if path == "/api/v1/collections" and method == "GET":
            self.listed = True
            return httpx.Response(200, json=[{"id": "other", "name": "🔬 BENCH · x"}])
        if path.startswith("/api/v1/collections/") and method == "DELETE":
            self.deleted.append(path.rsplit("/", 1)[-1])
            return httpx.Response(204)
        if path == "/api/v1/collections/c1" and method == "PATCH":
            self.patched = body
            return httpx.Response(200, json={})
        if path == "/api/v1/documents":
            if self._upload_fails:
                return httpx.Response(503, json={"detail": "storage down"})
            self.uploads.append(request.content.decode("latin-1"))
            return httpx.Response(202, json={"job_id": f"j{len(self.uploads)}"})
        if path.startswith("/api/v1/jobs/"):
            return httpx.Response(200, json={"status": "done"})
        if path == "/api/v1/collections/c1/search":
            return self.__search(body)
        return httpx.Response(404)

    def __search(self, body: dict) -> httpx.Response:
        """Gold first under rerank; a PDF distractor first otherwise; one query always fails."""
        self.searches.append(body)
        if body["query"] == FAILING:
            return httpx.Response(500, json={"detail": "boom"})
        query = next(q for q in FusionCorpus.queries if q.question == body["query"])
        gold = {"filename": query.filename, "text": query.evidence}
        # A distractor from another file carrying the evidence text: must NOT count as relevant.
        decoy = {"filename": "decoy.pdf", "text": query.evidence}
        reranked = body["rerank"] and self._rerank_works
        hits = [gold, decoy] if reranked else [decoy, gold]
        kind = "cross_encoder_rerank" if reranked else f"{body['fusion']}_fusion"
        return httpx.Response(200, json={"hits": hits, "score_kind": kind})

    def __metrics(self) -> str:
        """One branch observation per search served so far: both 0.5, dense 0.3, sparse 0.2."""
        n = len(self.searches)
        return "\n".join(
            f'{_METRIC}_sum{{branch="{branch}"}} {share * n}\n{_METRIC}_count{{branch="{branch}"}} {n}'
            for branch, share in (("both", 0.5), ("dense_only", 0.3), ("sparse_only", 0.2))
        )


__all__ = ["FAILING", "FakeApi"]
