#!/usr/bin/env python3
"""Keep Archeo's download engine identical to the Drops web backend.

Usage:
    python scripts/web_diff.py --backend /path/to/drops-web-backend          # show differences
    python scripts/web_diff.py --backend /path/to/drops-web-backend --sync   # re-copy from backend

The engine files in ``engine/`` are verbatim copies of the backend files listed
in ``COPIED``. The only allowed change is the import rewrite in ``REWRITES``
(backend modules are top-level, Archeo's are inside the ``engine`` package).
Everything Archeo does differently lives in ``engine/local.py`` and
``engine/__init__.py``, never inside the copied files.

The diff is function-by-function (via ``ast``), then the backend commits that
touched the copied files after the commit recorded in ``engine/WEB_SOURCE.md``.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "engine"
TESTS = ROOT / "tests" / "engine"
SOURCE_MD = ENGINE / "WEB_SOURCE.md"

# backend relative path -> archeo path
COPIED = {
    "backend/download_engine.py": ENGINE / "download_engine.py",
    "backend/media_core.py": ENGINE / "media_core.py",
    "backend/dropsoul/resolver.py": ENGINE / "resolver.py",
}

# Backend tests ported verbatim (imports rewritten). API-level tests that need
# the web app (FastAPI, DB, R2) are dropped by name in DROPPED_TESTS.
COPIED_TESTS = {
    "backend/tests/test_download_reliability.py": TESTS / "test_download_reliability.py",
    "backend/tests/test_explicit_fallback_state.py": TESTS / "test_explicit_fallback_state.py",
    "backend/tests/test_dropsoul_resolver.py": TESTS / "test_resolver.py",
}
DROPPED_TESTS = {
    # needs web_app + TestClient (job store / HTTP API), not part of the engine
    "test_explicit_fallback_state.py": ["test_api_exposes_explicit_fallback_flag_only"],
}

REWRITES = [
    (r"^(\s*)from media_core import", r"\1from engine.media_core import"),
    (r"^(\s*)import media_core$", r"\1from engine import media_core"),
    (r"^(\s*)import download_engine$", r"\1from engine import download_engine"),
    (r"^(\s*)from download_engine import", r"\1from engine.download_engine import"),
    (r"^(\s*)from dropsoul\.resolver import", r"\1from engine.resolver import"),
    (r"^(\s*)import web_app$", r"\1web_app = None  # web API not ported (see DROPPED_TESTS)"),
]


def rewrite(text: str) -> str:
    out = []
    for line in text.splitlines(keepends=True):
        for pat, rep in REWRITES:
            line = re.sub(pat, rep, line)
        out.append(line)
    return "".join(out)


def drop_tests(text: str, names: list[str]) -> str:
    if not names:
        return text
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    spans = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            start = min([d.lineno for d in node.decorator_list] + [node.lineno]) - 1
            spans.append((start, node.end_lineno))
    for start, end in sorted(spans, reverse=True):
        del lines[start:end]
    return "".join(lines)


def recorded_commit() -> str | None:
    if not SOURCE_MD.exists():
        return None
    m = re.search(r"Backend commit:\s*`?([0-9a-f]{7,40})`?", SOURCE_MD.read_text())
    return m.group(1) if m else None


def git(backend: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(backend), *args], capture_output=True, text=True, check=True).stdout.strip()


def backend_text(backend: Path, rel: str, commit: str | None) -> str:
    if commit:
        return git(backend, "show", f"{commit}:{rel}") + "\n"
    return (backend / rel).read_text()


def functions(text: str) -> dict[str, str]:
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([d.lineno for d in node.decorator_list] + [node.lineno]) - 1
            out[node.name] = "".join(lines[start:node.end_lineno])
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name):
                    out[t.id] = "".join(lines[node.lineno - 1:node.end_lineno])
    return out


def diff(backend: Path, use_head: bool) -> int:
    commit = None if use_head else recorded_commit()
    label = "backend working tree" if use_head else f"backend @ {commit}"
    changed = 0
    for rel, local in COPIED.items():
        web = rewrite(backend_text(backend, rel, commit))
        mine = local.read_text()
        wf, mf = functions(web), functions(mine)
        print(f"\n== {local.relative_to(ROOT)}  vs  {rel} ({label})")
        for name in sorted(set(wf) | set(mf)):
            if name not in mf:
                status = "MANCANTE in Archeo"
            elif name not in wf:
                status = "solo in Archeo"
            elif wf[name] == mf[name]:
                continue
            else:
                status = "CAMBIATA"
            changed += 1
            print(f"  {status}: {name}")
            if name in wf and name in mf:
                sys.stdout.writelines(difflib.unified_diff(
                    wf[name].splitlines(keepends=True), mf[name].splitlines(keepends=True),
                    fromfile=f"web:{name}", tofile=f"archeo:{name}", n=1,
                ))
        if web == mine:
            print("  identico (a parte gli import riscritti)")
        elif not changed:
            print("  differenze fuori dalle funzioni (import/commenti):")
            sys.stdout.writelines(difflib.unified_diff(web.splitlines(True), mine.splitlines(True), n=0))
    commit = recorded_commit()
    if commit:
        log = git(backend, "log", "--oneline", f"{commit}..HEAD", "--", *COPIED.keys())
        print(f"\n== commit del backend dopo {commit} sui file copiati:")
        print(log or "  nessuno: Archeo e' allineato")
    return 1 if changed else 0


def sync(backend: Path) -> None:
    head = git(backend, "rev-parse", "--short", "HEAD")
    ENGINE.mkdir(exist_ok=True)
    TESTS.mkdir(parents=True, exist_ok=True)
    for rel, local in COPIED.items():
        local.write_text(rewrite((backend / rel).read_text()))
        print(f"copiato {rel} -> {local.relative_to(ROOT)}")
    for rel, local in COPIED_TESTS.items():
        text = rewrite((backend / rel).read_text())
        text = drop_tests(text, DROPPED_TESTS.get(Path(rel).name, []))
        local.write_text(text)
        print(f"copiato {rel} -> {local.relative_to(ROOT)}")
    md = SOURCE_MD.read_text() if SOURCE_MD.exists() else ""
    md = re.sub(r"Backend commit:\s*`?[0-9a-f]{7,40}`?", f"Backend commit: `{head}`", md)
    SOURCE_MD.write_text(md)
    print(f"WEB_SOURCE.md -> {head}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", required=True, type=Path, help="path of the drops-web-backend repo")
    ap.add_argument("--sync", action="store_true", help="re-copy engine files and tests from the backend")
    ap.add_argument("--head", action="store_true", help="compare with the backend working tree, not the recorded commit")
    a = ap.parse_args()
    if a.sync:
        sync(a.backend)
        return 0
    return diff(a.backend, a.head)


if __name__ == "__main__":
    sys.exit(main())
