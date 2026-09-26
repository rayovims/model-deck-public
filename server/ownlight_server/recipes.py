"""Explicitly installed pair runtimes for checkpoints beyond generic vLLM.

A recipe pins one checkpoint revision to one launcher the owner installed on the
head; both come from the catalog, and the launcher's digest must match before a
profile may use it.
"""
import hashlib
from pathlib import Path

RECIPES = {}


def recipe_for(artifact):
    """The recipe whose pinned checkpoint this artifact is, or None."""
    if not artifact:
        return None
    for recipe in RECIPES.values():
        pinned = recipe['artifact']
        if all(artifact.get(key) == pinned[key] for key in ('id', 'repo', 'revision', 'format')):
            return recipe
    return None


def installed(recipe):
    path = Path(recipe['launcher'])
    try:
        return path.is_file() and path.stat().st_size < 32768 and hashlib.sha256(path.read_bytes()).hexdigest() == recipe['launcherSha256']
    except OSError:
        return False


def usable(artifact):
    """The recipe for this artifact when its verified launcher is installed."""
    recipe = recipe_for(artifact)
    return recipe if recipe and installed(recipe) else None
