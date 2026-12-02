# ====== Code Summary ======
# Puts the app root (app/) on sys.path for the app-side characterization tests so ``from backend...``
# resolves, the same way tests/units/search/conftest.py does: the PATH only, no app boot (these tests
# drive app services directly, not HTTP routes). The worker root is never added, so there is no
# top-level ``backend`` package collision between the app and the worker.

# ====== Standard Library Imports ======
import pathlib
import sys

APP_DIR = pathlib.Path(__file__).resolve().parents[4] / "app"

# Register the app root at collection time so top-level ``backend.*`` / ``config`` imports resolve.
_app_dir_str = str(APP_DIR)
if _app_dir_str not in sys.path:
    sys.path.insert(0, _app_dir_str)
