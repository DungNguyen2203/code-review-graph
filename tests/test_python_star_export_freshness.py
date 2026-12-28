"""One process that builds and updates a graph more than once reads star exports anew.

``pkg/__init__.py`` with ``from .item import *`` passes on whatever item.py
defines, so its exports change while its own bytes stay the same. Watch mode,
the daemon and the MCP server stay in one process for all their updates.
"""
import pytest

from code_review_graph.graph import GraphStore
from code_review_graph.incremental import full_build, incremental_update

APP = "from pkg import extra\n\ndef run():\n    return extra()\n"
MAKE = "def make():\n    return 1\n"
EXTRA = "def extra():\n    return 2\n"


def _write(repo, files):
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _call_targets(store, repo):
    prefix = f"{repo.as_posix()}/"
    return [
        row[0].removeprefix(prefix) for row in store._conn.execute(
            "SELECT target_qualified FROM edges "
            "WHERE kind = 'CALLS' AND source_qualified LIKE '%app.py::run'",
        )
    ]


@pytest.mark.parametrize("rebuild", [False, True], ids=["update", "build"])
@pytest.mark.parametrize(
    ("before", "after", "first", "then"),
    [
        (
            {"pkg/__init__.py": "from .item import *\n", "pkg/item.py": MAKE},
            {"pkg/item.py": MAKE + "\n" + EXTRA},
            "extra", "pkg/item.py::extra",
        ),
        (
            {
                "pkg/__init__.py": "from .item import *\nfrom .other import *\n",
                "pkg/item.py": EXTRA, "pkg/other.py": MAKE,
            },
            {"pkg/item.py": MAKE, "pkg/other.py": EXTRA},
            "pkg/item.py::extra", "pkg/other.py::extra",
        ),
        (
            {"pkg/__init__.py": "from .item import *\n", "pkg/item.py": EXTRA},
            {"pkg/item.py": MAKE},
            "pkg/item.py::extra", "extra",
        ),
    ],
    ids=["added", "moved", "removed"],
)
def test_star_export_follows_the_other_module(tmp_path, before, after, first, then, rebuild):
    repo = tmp_path / "repo"
    _write(repo, {"app.py": APP, **before})
    with GraphStore(tmp_path / "graph.db") as store:
        full_build(repo, store)
        assert _call_targets(store, repo) == [first]

        _write(repo, after)
        if rebuild:
            full_build(repo, store)
        else:
            incremental_update(
                repo, store, changed_files=list(after), reconcile_stale=False,
            )
        assert _call_targets(store, repo) == [then]
