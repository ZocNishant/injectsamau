import importlib

import injectsamau

SUBPACKAGES = ["generator", "models", "train", "eval", "xai", "demo"]


def test_version():
    assert injectsamau.__version__ == "0.1.0"


def test_subpackages_import():
    for name in SUBPACKAGES:
        importlib.import_module(f"injectsamau.{name}")
