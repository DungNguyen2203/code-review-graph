"""A file that an import was waiting for reaches its importers in an update.

An import of a file that does not exist yet is stored as written. When the
file was added later, an update read only that file, so its callers and
importers were missing until the next full build.
"""
import subprocess
from pathlib import Path

import pytest

from code_review_graph.graph import GraphStore
from code_review_graph.incremental import full_build, incremental_update

PY_ITEM = "def make():\n    return 1\n"
TS_ITEM = "export function make() { return 1; }\n"
TS_CALL = "export function run() { return make(); }\n"

# name: (files before, new files, an importer that must be read again)
CASES = {
    "python module": (
        {
            "pkg/__init__.py": "",
            "app.py": "from pkg.item import make\n\ndef run():\n    return make()\n",
        },
        {"pkg/item.py": PY_ITEM},
        "app.py",
    ),
    "python package": (
        {"app.py": "from pkg.sub import make\n\ndef run():\n    return make()\n"},
        {"pkg/__init__.py": "", "pkg/sub/__init__.py": PY_ITEM},
        "app.py",
    ),
    "python relative": (
        {
            "pkg/__init__.py": "",
            "pkg/app.py": "from .item import make\n\ndef run():\n    return make()\n",
        },
        {"pkg/item.py": PY_ITEM},
        "pkg/app.py",
    ),
    "python submodule by name": (
        {
            "pkg/__init__.py": "",
            "app.py": "from pkg import item\n\ndef run():\n    return item.make()\n",
        },
        {"pkg/item.py": PY_ITEM},
        "app.py",
    ),
    "python submodule of a folder": (
        {"ns/app.py": "from . import item\n\ndef run():\n    return item.make()\n"},
        {"ns/item.py": PY_ITEM},
        "ns/app.py",
    ),
    "typescript": (
        {"app.ts": "import { make } from './item';\n" + TS_CALL},
        {"item.ts": TS_ITEM},
        "app.ts",
    ),
    "typescript index": (
        {"app.ts": "import { make } from './item';\n" + TS_CALL},
        {"item/index.ts": TS_ITEM},
        "app.ts",
    ),
    "typescript through another file": (
        {
            "lib/index.ts": "import { make } from './item';\nexport { make };\n",
            "app.ts": "import { make } from './lib';\n" + TS_CALL,
        },
        {"lib/item.ts": TS_ITEM},
        "app.ts",
    ),
    "typescript own folder": (
        {"lib/app.ts": "import { make } from '.';\n" + TS_CALL},
        {"lib/index.ts": TS_ITEM},
        "lib/app.ts",
    ),
    "typescript path alias": (
        {
            "tsconfig.json":
                '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}',
            "app.ts": "import { make } from '@/item';\n" + TS_CALL,
        },
        {"src/item.ts": TS_ITEM},
        "app.ts",
    ),
    "npm workspace": (
        {
            "package.json": '{"name": "root", "workspaces": ["packages/*"]}',
            "packages/ui/package.json": '{"name": "@acme/ui", "main": "src/index.ts"}',
            "app/app.ts": "import { make } from '@acme/ui';\n" + TS_CALL,
        },
        {"packages/ui/src/index.ts": TS_ITEM},
        "app/app.ts",
    ),
    "java": (
        {
            "src/a/App.java": "package a;\nimport b.Item;\n"
            "class App { int run() { return Item.make(); } }\n",
        },
        {
            "src/b/Item.java": "package b;\n"
            "public class Item { public static int make() { return 1; } }\n",
        },
        "src/a/App.java",
    ),
    "go package": (
        {
            "go.mod": "module example.com/m\n",
            "app.go": 'package main\nimport "example.com/m/item"\n'
            "func run() int { return item.Make() }\n",
        },
        {"item/item.go": "package item\nfunc Make() int { return 1 }\n"},
        "app.go",
    ),
    "ruby require_relative": (
        {"tasks/app.rb": "require_relative 'item'\n"},
        {"tasks/item.rb": "def make\n  1\nend\n"},
        "tasks/app.rb",
    ),
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@test", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        check=True, capture_output=True,
    )


def _write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "files")


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _write(repo, files)
    return repo


def _edges(store: GraphStore) -> set[tuple]:
    return {
        tuple(row) for row in store._conn.execute(
            "SELECT kind, source_qualified, target_qualified, line, extra, confidence, "
            "target_resolution FROM edges",
        )
    }


def _fresh_edges(repo: Path, db: Path) -> set[tuple]:
    with GraphStore(db) as store:
        full_build(repo, store)
        return _edges(store)


@pytest.mark.parametrize("watch", [False, True], ids=["git", "watch"])
@pytest.mark.parametrize("case", CASES)
def test_update_equals_a_full_build(tmp_path, case, watch):
    before, added, importer = CASES[case]
    repo = _repo(tmp_path, before)
    with GraphStore(tmp_path / "graph.db") as store:
        full_build(repo, store)
        _write(repo, added)
        if watch:
            result = incremental_update(
                repo, store, changed_files=list(added), reconcile_stale=False,
            )
        else:
            result = incremental_update(repo, store)
        updated = _edges(store)

    assert result["errors"] == []
    assert importer in {Path(path).as_posix() for path in result["dependent_files"]}
    assert updated == _fresh_edges(repo, tmp_path / "fresh.db")


def test_other_files_are_not_read_again(tmp_path):
    repo = _repo(tmp_path, {
        "pkg/__init__.py": "",
        "uses_package.py": "import pkg\n\ndef run():\n    return pkg\n",
        "outside.py": "import item\nfrom other.item import make\nimport os\n",
        "app.ts": "import { item } from 'item';\nimport { x } from './other/item';\n",
        "resolved.py": "from uses_package import run\n",
    })
    with GraphStore(tmp_path / "graph.db") as store:
        full_build(repo, store)
        _write(repo, {"pkg/item.py": PY_ITEM})
        result = incremental_update(repo, store)

    assert result["dependent_files"] == []
