# ====== Code Summary ======
# BodyLimitRules — which request bodies the body-limit gate caps, and at how many bytes. A rule names
# one route (its method and its concrete-path pattern), the most bytes its whole request body may
# carry, and the status its refusal keeps (the one the route's own size check has always answered).
# The upload routes are multipart: FastAPI parses (and spools to disk) the WHOLE body before their
# handler runs, so a handler-side size check does not protect the disk; the gate applies these
# ceilings to the raw stream instead, before the multipart parser sees a byte. It protects the disk
# and the parser, not the bandwidth: the server still receives and discards the rest of a refused
# body (cutting the connection would hide the refusal from the client), which the reverse proxy
# bounds if it must.

# ====== Standard Library Imports ======
import re
from dataclasses import dataclass

# Room for the multipart framing around the file: the boundaries, the part headers and the small form
# fields (collection id, metadata JSON, target name...). Starlette caps each non-file field at 1 MiB,
# so 2 MiB covers a realistic form without letting the body run far past the file's own ceiling.
MULTIPART_ALLOWANCE_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class BodyLimitRule:
    """
    One capped route: a request matching ``method`` and ``path`` may carry at most ``max_bytes``.

    Attributes:
        method (str): The HTTP method, upper case (``POST``).
        path (re.Pattern[str]): A full-match pattern over the concrete request path.
        max_bytes (int): The most bytes of the whole request body.
        status_code (int): The status of a refusal: 413, or the 422 a route's own size check has
            always answered (published clients map it to their validation error).
    """

    method: str
    path: re.Pattern[str]
    max_bytes: int
    status_code: int = 413


class BodyLimitRules:
    """The set of capped routes the body-limit gate looks a request up in."""

    def __init__(self, rules: list[BodyLimitRule]) -> None:
        """
        Hold the rules, first match wins.

        Args:
            rules (list[BodyLimitRule]): The capped routes.
        """
        # 1. A tuple: the rules are fixed once the composition root has built them.
        self._rules = tuple(rules)

    @classmethod
    def for_upload_routes(
        cls, *, document_max_bytes: int, import_max_bytes: int, preview_max_bytes: int
    ) -> "BodyLimitRules":
        """
        Build the rules of the API's multipart upload routes, each its file ceiling plus the framing.

        A document's own ceiling is per collection (``max_file_size_bytes``), and the collection is
        named inside the multipart body: the stream can only be held to the deployment-wide ceiling,
        and the handler still enforces the collection's own, smaller one.

        Args:
            document_max_bytes (int): The most bytes of one uploaded document (any collection).
            import_max_bytes (int): The most bytes of one uploaded import bundle.
            preview_max_bytes (int): The most bytes of one uploaded dry-run source.

        Returns:
            BodyLimitRules: The rules of ``POST /documents``, ``POST /collections/import`` and the two
                pipeline preview routes, each refusing with the status its size check already used
                (422 for a document and a preview source, 413 for a bundle).

        Raises:
            ValueError: When a ceiling is not a positive number of bytes (a misconfigured boot).
        """
        # 1. A zero or negative ceiling would refuse every upload: fail the boot instead.
        ceilings = {
            "document_max_bytes": document_max_bytes,
            "import_max_bytes": import_max_bytes,
            "preview_max_bytes": preview_max_bytes,
        }
        invalid = sorted(name for name, value in ceilings.items() if value <= 0)
        if invalid:
            raise ValueError(f"Upload body ceilings must be positive byte counts: {invalid}")

        # 2. One rule per multipart route (a route that receives a file belongs here: a unit test
        #    walks the app's routes and fails on an uncapped one).
        return cls(
            [
                BodyLimitRule(
                    "POST",
                    re.compile(r"/api/v1/documents"),
                    document_max_bytes + MULTIPART_ALLOWANCE_BYTES,
                    status_code=422,
                ),
                BodyLimitRule(
                    "POST",
                    re.compile(r"/api/v1/collections/import"),
                    import_max_bytes + MULTIPART_ALLOWANCE_BYTES,
                ),
                BodyLimitRule(
                    "POST",
                    re.compile(r"/api/v1/collections/[^/]+/pipeline/preview(?:/jobs)?"),
                    preview_max_bytes + MULTIPART_ALLOWANCE_BYTES,
                    status_code=422,
                ),
            ]
        )

    def rule_for(self, method: str, path: str) -> BodyLimitRule | None:
        """
        Return the rule capping a request, or None when its route is not capped.

        Args:
            method (str): The request method.
            path (str): The concrete request path.

        Returns:
            BodyLimitRule | None: The route's ceiling and refusal status, or None (no cap).
        """
        # 1. First rule whose method and full path match.
        for rule in self._rules:
            if rule.method == method and rule.path.fullmatch(path):
                return rule
        return None


__all__ = ["BodyLimitRule", "BodyLimitRules", "MULTIPART_ALLOWANCE_BYTES"]
