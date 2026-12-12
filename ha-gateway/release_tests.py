"""Dependency-free release regression runner.

The production Python environment intentionally stays lean, so the release
pipeline must not depend on pytest. This runner covers the same small, explicit
test surface and supplies the only built-in fixture the suite uses: tmp_path.
"""

from __future__ import annotations

import importlib.util
import inspect
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path


ROOT = Path(__file__).resolve().parent
TESTS = ROOT / "tests"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(TESTS))


def main() -> int:
    failures: list[tuple[str, str]] = []
    total = 0
    for path in sorted(TESTS.glob("test_*.py")):
        module_name = "release_" + path.stem
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            failures.append((path.name, "could not load module"))
            continue
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception:
            failures.append((path.name, traceback.format_exc()))
            continue
        for name, fn in inspect.getmembers(module, inspect.isfunction):
            if not name.startswith("test_") or fn.__module__ != module_name:
                continue
            total += 1
            try:
                params = inspect.signature(fn).parameters
                if not params:
                    fn()
                elif list(params) == ["tmp_path"]:
                    d = tempfile.mkdtemp(prefix="ha-release-test-")
                    try:
                        fn(Path(d))
                    finally:
                        # Some existing test teardowns leave their Storage
                        # handle open on Windows. The assertions have already
                        # completed; a temp cleanup leak must not masquerade as
                        # a product regression in release gating.
                        shutil.rmtree(d, ignore_errors=True)
                else:
                    raise AssertionError(
                        "unsupported test parameters: " + ", ".join(params)
                    )
            except Exception:
                failures.append((f"{path.name}::{name}", traceback.format_exc()))

    for label, detail in failures:
        print(f"FAIL {label}", file=sys.stderr)
        print(detail, file=sys.stderr)
    if failures:
        print(f"{len(failures)} failure(s) out of {total} tests", file=sys.stderr)
        return 1
    print(f"{total} tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
