# ====== Code Summary ======
# Public facade of the SDK models: every request and response model, enum and constant a caller imports
# from ``docforge_sdk.models``. The re-exports are kept in two private modules by theme, the platform
# models (shared vocabulary, auth, audit, health, jobs...) and the collection models (contract, documents,
# corpus, search, pipelines...); each lists its names in its ``__all__``, and this facade exposes their
# union. To export a new model, import it in the right one and add it to that module's ``__all__``.

# ====== Local Project Imports ======
from . import _collection_models, _platform_models
from ._collection_models import *  # noqa: F403
from ._platform_models import *  # noqa: F403

# ------------------- Public API ------------------- #
# Extended from the two lists, the form mypy and pyright resolve statically, so a strict type checker
# still sees every name as re-exported.
__all__: list[str] = []
__all__ += _platform_models.__all__
__all__ += _collection_models.__all__
