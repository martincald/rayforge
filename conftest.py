import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import settings

# Property tests give the same answer on every run; `hunt` searches
# further with new random examples (HYPOTHESIS_PROFILE=hunt).
settings.register_profile(
    "swiftcut", derandomize=True, deadline=None, database=None
)
settings.register_profile(
    "hunt", max_examples=2000, deadline=None, database=None
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "swiftcut"))

# The same test config dir tests/conftest.py sets, before anything
# imports swiftcut.config: the addon tests do not load tests/conftest.py,
# and without it they wrote to the user's real config dir.
os.environ["RAYFORGE_CONFIG_DIR"] = str(
    Path(tempfile.gettempdir())
    / f"rayforge_test_config{os.environ.get('PYTEST_XDIST_WORKER', '')}"
)

_root_dir = Path(__file__).parent
_builtin_addons = _root_dir / "swiftcut" / "builtin_addons"
_private_addons = _root_dir / "swiftcut" / "private_addons"

for _addon_dir in [_builtin_addons, _private_addons]:
    if not _addon_dir.exists():
        continue
    for _addon_path in _addon_dir.iterdir():
        if _addon_path.is_dir():
            _resolved = _addon_path.resolve()
            if str(_resolved) not in sys.path:
                sys.path.insert(0, str(_resolved))


@pytest.fixture(autouse=True)
def no_builtin_recipe_sync(monkeypatch):
    """
    Keeps the context's RecipeManager from syncing the bundled recipes.

    USER_RECIPES_DIR is the shared test config directory and no fixture
    redirects it, so synced built-ins would be picked by every test that
    adds a step. Tests of the sync pass a defaults file themselves.

    It lives here so that it also covers the addon test paths. config is
    imported in the fixture, not at the top of this file, so that it is
    not imported before tests/conftest.py sets RAYFORGE_CONFIG_DIR.
    """
    from swiftcut import config

    monkeypatch.setattr(config, "BUILTIN_RECIPES_FILE", None)


@pytest.fixture(autouse=True)
def no_context_left_behind():
    """
    Ends the context a test leaves, so that the next one gets its own.

    tests/conftest.py does this for the tests below it; the addon tests
    do not load that file. A context they left holds the bundled lab
    machines, and the next test's job builder then started their driver.
    """
    yield
    module = sys.modules.get("swiftcut.context")
    if module is None or module._context_instance is None:
        return
    asyncio.run(module._context_instance.shutdown())
    module._context_instance = None


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config):
    """
    Workers for ``-n auto``: one per core, but no more than one per
    3 GB of RAM (2 on an 8 GB machine). ``-n 0`` runs serially.
    """
    cores = os.cpu_count() or 1
    try:
        ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return min(cores, 2)
    # More than 12 gains nothing here (about 60 s from 8 workers up).
    return max(1, min(cores, round(ram / 2**30) // 3, 12))
