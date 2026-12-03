# ====== Code Summary ======
# The environment of a worker subprocess test: the worker's ``backend`` and ``config`` packages
# collide with the app's in the shared pytest session, so the tests that import the worker's lifespan
# run it in an isolated interpreter rooted at ``worker/``, with this environment.

# ====== Standard Library Imports ======
from pathlib import Path

# src/docforge/ and the worker's own root (contains ``config/`` + ``backend/``).
DOCFORGE_ROOT = Path(__file__).resolve().parents[3]
WORKER_ROOT = DOCFORGE_ROOT / "worker"

# A hang guard, not a speed check: the subprocess imports the whole worker graph (qdrant_client,
# langchain, openai...), which takes 35 to 50 s on a Windows checkout and more under a full suite run.
SUBPROCESS_TIMEOUT_S = 300

# Minimal env for the worker's RUNTIME_CONFIG import: every var without a default in
# worker/config/runtime_config.py, plus the 5 mandatory LOGGING_* vars. Values are throwaway —
# nothing here ever opens a real connection.
WORKER_ENV = {
    "REDIS_URL": "redis://localhost:1/0",
    "POSTGRES_DSN": "postgresql+asyncpg://u:p@localhost/db",
    "QDRANT_URL": "http://localhost:1",
    "S3_ENDPOINT_URL": "http://localhost:1",
    "S3_ACCESS_KEY": "x",
    "S3_SECRET_KEY": "x",
    "S3_BUCKET": "x",
    "LOGGING_CONSOLE_LEVEL": "INFO",
    "LOGGING_FILE_LEVEL": "DEBUG",
    "LOGGING_ENABLE_CONSOLE": "false",
    "LOGGING_ENABLE_FILE": "false",
    "LOGGING_LPP_FORMAT": "ShortFormat",
}
