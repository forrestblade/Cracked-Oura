"""The ringlink-py310 CI job runs every test that can run in ringlink's venv.

That job lists its test files by hand (the rest need the backend's
packages). A new ring link test file that only needs ringlink's own code
belongs in the list too, or it never runs on Python 3.10.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CI = REPO / ".github" / "workflows" / "ci.yml"

# ringlink's flat modules and its vendored package.
RINGLINK = {p.stem for p in (REPO / "ringlink").glob("*.py")} | {"openring"}
# Backend modules that are stdlib only and import fine in ringlink's venv.
BACKEND_OK = {"backend.src.sync_lock", "backend.src.pyexe", "backend.src.paths"}
STDLIB = set(sys.stdlib_module_names) | {"__future__"}
# The CI job installs only pytest: anything else (the BLE driver,
# cryptography, pyserial, the backend's packages) rules a test out.
TEST_ONLY = {"pytest", "conftest"}


def _imports(path: Path) -> list[str]:
    """Every module a file imports, anywhere in it, with full dotted names
    (`from backend.src import pyexe` gives backend.src.pyexe)."""
    out: list[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            if node.module in ("backend", "backend.src"):
                out += [f"{node.module}.{a.name}" for a in node.names]
            else:
                out.append(node.module)
    return out


def runs_in_ringlink_venv(path: Path) -> bool:
    """True for a test that imports ring link code and nothing outside
    the stdlib, pytest, ringlink and the stdlib-only backend modules."""
    mods = _imports(path)
    uses_ringlink = False
    for m in mods:
        top = m.split(".")[0]
        if top in RINGLINK or m in BACKEND_OK:
            uses_ringlink = True
        elif top in STDLIB or top in TEST_ONLY:
            continue
        else:
            return False
    return uses_ringlink


def ci_py310_job() -> str:
    job = re.search(r"^  ringlink-py310:\n(.*?)(?=^  \S)", CI.read_text(),
                    re.S | re.M)
    assert job, "no ringlink-py310 job in ci.yml"
    return job.group(1)


def ci_py310_tests() -> set[str]:
    return set(re.findall(r"tests/test_\w+\.py", ci_py310_job()))


def test_ci_py310_lists_every_ring_link_test():
    want = {f"tests/{p.name}" for p in sorted((REPO / "tests").glob("test_*.py"))
            if runs_in_ringlink_venv(p)}
    assert want, "found no ring link tests; the import check is broken"
    assert ci_py310_tests() == want


def test_import_check_tells_ring_link_tests_from_backend_tests():
    tests = REPO / "tests"
    assert runs_in_ringlink_venv(tests / "test_sync_ring.py")
    assert runs_in_ringlink_venv(tests / "test_pyexe.py")
    # decode_events, but also SQLAlchemy and the backend's parser.
    assert not runs_in_ringlink_venv(tests / "test_export_csv.py")
    # stdlib only, but no ring link code.
    assert not runs_in_ringlink_venv(tests / "test_gitignore.py")


def test_conftest_imports_fine_in_the_ringlink_venv():
    # pytest loads conftest.py before every listed test, so it may import
    # only what that job has: the stdlib, pytest, ring link code and the
    # stdlib-only backend modules.
    for m in _imports(REPO / "tests" / "conftest.py"):
        top = m.split(".")[0]
        assert (top in STDLIB or top in TEST_ONLY or top in RINGLINK
                or m in BACKEND_OK), m


def test_ci_py310_compiles_the_backend_code_it_imports():
    compile_ = re.search(r"run: python -m compileall (.*)", ci_py310_job())
    assert compile_, "no compileall step in the ringlink-py310 job"
    for m in BACKEND_OK:
        assert m.replace(".", "/") + ".py" in compile_.group(1).split(), m
