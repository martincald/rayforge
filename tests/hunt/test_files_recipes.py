"""A recipe change that did not reach the disk is not passed over."""

import os
from contextlib import contextmanager

import pytest

from swiftcut.core.recipe import Recipe
from swiftcut.core.recipe_manager import RecipeManager


@contextmanager
def a_folder_that_refuses(folder):
    """As a read-only share, or a disk with no room left."""
    folder.chmod(0o500)
    try:
        yield
    finally:
        folder.chmod(0o700)


@pytest.mark.xfail(strict=True, reason="the error is only logged")
@pytest.mark.parametrize("change", ["add", "edit", "delete"])
def test_a_recipe_change_that_is_not_kept_is_told(tmp_path, change):
    if os.geteuid() == 0:
        pytest.skip("root writes anywhere")
    manager = RecipeManager(tmp_path)
    recipe = Recipe(name="3 mm birch")
    if change != "add":
        manager.add_recipe(recipe)

    with a_folder_that_refuses(tmp_path):
        try:
            if change == "add":
                answer = manager.add_recipe(recipe)
            elif change == "edit":
                recipe.name = "3 mm birch, tested"
                answer = manager.save_recipe(recipe)
            else:
                answer = manager.delete_recipe(recipe.uid)
            told = answer is False
        except OSError:
            told = True

    def as_seen(recipes) -> list[str]:
        return [r.name for r in recipes.values()]

    next_start = RecipeManager(tmp_path)
    kept = as_seen(next_start.recipes) == as_seen(manager.recipes)
    assert kept or told, (
        f"now {as_seen(manager.recipes)}, "
        f"after a restart {as_seen(next_start.recipes)}"
    )
