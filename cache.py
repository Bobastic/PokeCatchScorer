"""Results kept in .cache, so a run only computes what changed.

A result is found again while its arguments and the code its function reaches are the same. So a cached function
must get everything through its arguments (no file, clock or setting), with a repr() that says all about them.
"""

import ast
import hashlib
import inspect
import pickle
import sqlite3
from concurrent.futures import ProcessPoolExecutor
from functools import cache, partial
from pathlib import Path

ROOT = Path(__file__).parent
KEEP_DAYS = 14  # Unused results stay this long, so going back to a previous formula is instant.

workers = cache(ProcessPoolExecutor)


def digest(value) -> bytes:
    return hashlib.sha256(repr(value).encode()).digest()[:16]


@cache
def _module(file: Path) -> tuple[list[tuple[set[str], set[str], str]], set[Path]]:
    """A file's top-level statements, as (names defined, names used, code), and the project files it imports."""
    tree = ast.parse(file.read_text(encoding="utf-8"))
    for node in ast.walk(tree):  # A docstring changes no result.
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and ast.get_docstring(node) is not None:
            node.body = node.body[1:] or [ast.Pass()]
    statements, imports = [], set()
    for stmt in tree.body:
        nodes = list(ast.walk(stmt))
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            names = [stmt.module] if isinstance(stmt, ast.ImportFrom) else [a.name for a in stmt.names]
            imports |= {path for name in names if (path := ROOT / f"{name}.py").exists()}
            continue
        if isinstance(stmt, ast.FunctionDef):
            defined = {stmt.name}
        elif isinstance(stmt, ast.ClassDef):  # Its methods too: `x.method` doesn't say which class x is.
            defined = {stmt.name, *(n.name for n in stmt.body if isinstance(n, ast.FunctionDef))}
        else:
            defined = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        used = {n.id for n in nodes if isinstance(n, ast.Name)} | {n.attr for n in nodes if isinstance(n, ast.Attribute)}
        statements.append((defined, used, ast.dump(stmt)))
    return statements, imports


@cache
def reach(f) -> tuple[str, ...]:
    """The code of f and of every project definition it can reach. Matched by name alone, so it may take too much, never too little."""
    files, todo = set(), {Path(inspect.getsourcefile(f)).resolve()}
    while todo:
        files.add(file := todo.pop())
        todo |= _module(file)[1] - files
    statements = [s for file in files for s in _module(file)[0]]
    names, found = {f.__name__}, set()
    while more := [s for s in statements if s[2] not in found and s[0] & names]:
        for _, used, code in more:
            names |= used
            found.add(code)
    return tuple(sorted(found))


@cache
def _db() -> sqlite3.Connection:
    (ROOT / ".cache").mkdir(exist_ok=True)
    db = sqlite3.connect(ROOT / ".cache" / "results.db", timeout=60)
    db.execute("CREATE TABLE IF NOT EXISTS results (key BLOB PRIMARY KEY, used TEXT, value BLOB) WITHOUT ROWID")
    db.execute("DELETE FROM results WHERE used < date('now', ?)", (f"-{KEEP_DAYS} days",))
    db.commit()
    return db


def _load(keys: list[bytes]) -> dict:
    db, found, stale = _db(), {}, []
    for key in keys:
        if row := db.execute("SELECT value, used < date('now') FROM results WHERE key = ?", (key,)).fetchone():
            found[key] = pickle.loads(row[0])
            if row[1]:
                stale.append((key,))
    if stale:
        with db:
            db.executemany("UPDATE results SET used = date('now') WHERE key = ?", stale)
    return found


def _save(results: dict) -> None:
    with _db() as db:
        db.executemany("INSERT OR REPLACE INTO results VALUES (?, date('now'), ?)",
                       [(key, pickle.dumps(value)) for key, value in results.items()])


def each(f, items, **shared) -> list:
    """[f(item, **shared) for item in items], computing the missing ones over every core."""
    items = list(items)
    base = digest((reach(f), sorted(shared.items())))
    keys = [base + digest(item) for item in items]  # Rows of a call sit together in the file: scattered, a hard disk takes minutes.
    found = _load(keys)
    missing = {key: item for key, item in zip(keys, items) if key not in found}
    if missing:
        chunk = max(1, len(missing) // 64)
        fresh = dict(zip(missing, workers().map(partial(f, **shared), missing.values(), chunksize=chunk)))
        _save(fresh)
        found |= fresh
    return [found[key] for key in keys]


def once(f, *args):
    """f(*args), run here rather than in a worker, so f can call each()."""
    key = digest((reach(f), args))
    found = _load([key])
    if key not in found:
        found[key] = f(*args)
        _save(found)
    return found[key]
