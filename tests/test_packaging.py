"""Every pybinbot folder with Python modules must ship in the wheel.

pyproject.toml lists the packages by hand. A folder missing from that list
is left out of the release while pybinbot/__init__.py still imports it, so
`import pybinbot` fails for every consumer (2.6.18 shipped without
pybinbot.streaming.hyperliquid).
"""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_every_module_folder_is_a_listed_package() -> None:
    listed = set(
        tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"][
            "packages"
        ]
    )
    folders = {
        ".".join(path.parent.relative_to(ROOT).parts)
        for path in (ROOT / "pybinbot").rglob("*.py")
        if "__pycache__" not in path.parts
    }

    assert folders - listed == set()
