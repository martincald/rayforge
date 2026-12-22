"""What the Mac app needs is in the Mac app.

The built-in add-ons go into the bundle as plain files (`_datas` in
SwiftCut.macos.spec), so PyInstaller does not read their imports. A
package that only an add-on uses is left out unless the spec or a hook
names it, and nothing notices when running from the source tree.
"""

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
ADDONS = ROOT / "swiftcut/builtin_addons"


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _imported(path: Path) -> set[str]:
    """The packages a file imports, anywhere in it."""
    found = set()
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Import):
            found |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and not node.level:
            found.add((node.module or "").split(".")[0])
    return found


def _named(path: Path) -> set[str]:
    """The packages the build script or a hook names in a string."""
    return {
        node.value.split(".")[0]
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def test_the_mac_app_has_every_package_an_addon_imports():
    addon_files = [
        path for path in ADDONS.rglob("*.py") if "tests" not in path.parts
    ]
    needed = set().union(*map(_imported, addon_files))
    needed -= set(sys.stdlib_module_names)
    # The add-ons' own packages, next to the files that import them.
    needed -= {path.name for path in ADDONS.glob("*/*") if path.is_dir()}

    collected = _named(ROOT / "SwiftCut.macos.spec")
    for path in (ROOT / "hooks").glob("*.py"):
        collected |= _named(path)
    for path in (ROOT / "swiftcut").rglob("*.py"):
        if ADDONS not in path.parents:
            collected |= _imported(path)

    assert {"raygeo", "numpy"} <= needed  # the search found the imports
    assert needed - collected == set()


def test_the_mac_app_leaves_the_test_packages_out():
    """scipy imports pytest in helpers that only its own tests call, and
    PyInstaller follows that import into all of pytest."""
    (excludes,) = [
        ast.literal_eval(node.value)
        for node in ast.walk(_tree(ROOT / "SwiftCut.macos.spec"))
        if isinstance(node, ast.keyword) and node.arg == "excludes"
    ]
    assert {"pytest", "_pytest", "hypothesis", "ruida_pa"} <= {*excludes}
