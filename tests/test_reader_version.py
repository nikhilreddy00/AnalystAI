"""1b-3d-3: `READER_VERSION` names what the reader reads. Each dataset version is stamped with the
version that read its bytes, and bytes an older one read are read again before they are answered
"existing" (an upload) or "unchanged" (an import's refresh). A reader change that keeps the
version would leave every stored version claiming a check the new rules never made, so its
fingerprint is pinned here: everything `_read_bytes` reaches (functions, classes and module
values, in csv_connector.py and the `connectors.base` names it imports, each as its AST without
docstrings: a comment is the same reader) and the parsers' locked versions. The gate, the queue
and the child are not the reader: their edits bump nothing.
ponytail: a value reached only through another module (agents.errors, a pandas default) is not
followed; the parsers' versions cover the libraries."""
import ast
import hashlib
import tomllib
from pathlib import Path

from connectors import csv_connector

ROOT = Path(__file__).resolve().parent.parent
PARSERS = ("pandas", "pyarrow", "numpy", "openpyxl", "lxml", "chardet")
# READER_VERSION → the reader's fingerprint when it was set (a history: never edit a row). The
# AST's dump is Python 3.11's (CI, the image, .python-version): a new minor version re-pins.
PINNED = {1: "57d37ee1aa60d032"}


def _defs(tree: ast.Module) -> dict[str, ast.AST]:
    """A module's top-level names: each function, class and assigned name, to its node."""
    out: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out[node.name] = node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                for name in ast.walk(target):
                    if isinstance(name, ast.Name):
                        out[name.id] = node
    return out


def _imported(tree: ast.Module, module: str) -> set[str]:
    return {a.asname or a.name for n in tree.body if isinstance(n, ast.ImportFrom)
            and n.module == module for a in n.names}


def _code(node: ast.AST) -> str:
    """The node as code: its AST, every docstring out."""
    node = ast.parse(ast.unparse(node)).body[0]
    for n in ast.walk(node):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and ast.get_docstring(n, clean=False) is not None:
            n.body = n.body[1:] or [ast.Pass()]
    return ast.dump(node)


def reached(root: Path = ROOT, start: str = "_read_bytes") -> dict[str, str]:
    """{module:name: code} of every name `start` reaches, by any reference (a call, a value passed
    on, a bound), in csv_connector.py and the connectors.base names it imports."""
    modules = {m: ast.parse((root / "connectors" / f"{m}.py").read_text())
               for m in ("csv_connector", "base")}
    defs = {m: _defs(t) for m, t in modules.items()}
    from_base = _imported(modules["csv_connector"], "connectors.base")
    out: dict[str, str] = {}
    todo = [("csv_connector", start)]
    while todo:
        module, name = todo.pop()
        if module == "csv_connector" and name in from_base:
            module = "base"
        if f"{module}:{name}" in out or name not in defs[module]:
            continue
        node = defs[module][name]
        out[f"{module}:{name}"] = _code(node)
        todo += [(module, n.id) for n in ast.walk(node) if isinstance(n, ast.Name)]
    return out


def parser_versions(root: Path = ROOT) -> dict[str, str]:
    lock = tomllib.loads((root / "uv.lock").read_text())
    return {p["name"]: p["version"] for p in lock["package"] if p["name"] in PARSERS}


def fingerprint(root: Path = ROOT) -> str:
    parts = sorted(f"{k}={v}" for k, v in reached(root).items())
    parts += sorted(f"{k}=={v}" for k, v in parser_versions(root).items())
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def test_the_reader_version_names_the_reader_it_stamps():
    """A change to what the reader reads, or to a parser's version, fails here until
    READER_VERSION is bumped: every stored version is then read again once, lazily."""
    now, version = fingerprint(), csv_connector.READER_VERSION
    assert PINNED.get(version) == now, (
        f"the reader changed since READER_VERSION {version} was pinned (fingerprint {now}): "
        f"bump READER_VERSION in connectors/csv_connector.py to {max(PINNED) + 1} and add "
        f"`{max(PINNED) + 1}: \"{now}\"` to PINNED in tests/test_reader_version.py")
    assert version == max(PINNED), "READER_VERSION is never set back: a stamp would lie"


def test_the_fingerprint_reaches_the_parsers_and_never_the_gate():
    """No vacuous pass: the walk reaches each format's parser, the shared bounds and the frame
    rule; the gate, the queue and the child (not the reader) bump nothing."""
    names = set(reached())
    assert {"csv_connector:_read_text_table", "csv_connector:_json_records",
            "csv_connector:_read_parquet", "csv_connector:_MAX_JSON_CELLS",
            "base:normalize_frame", "base:bounded_json"} <= names, sorted(names)
    assert not names & {"csv_connector:_gate", "csv_connector:_Turns", "csv_connector:_child",
                        "csv_connector:read_untrusted", "csv_connector:READER_VERSION"}
    assert set(parser_versions()) == set(PARSERS)


def test_a_reader_edit_changes_the_fingerprint(tmp_path):
    """The check goes red on a planted reader edit and on a parser bump (a copy of the tree);
    a docstring or code the reader never reaches keeps it."""
    for f in ("connectors/csv_connector.py", "connectors/base.py", "uv.lock"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text((ROOT / f).read_text())
    base, p = fingerprint(tmp_path), tmp_path / "connectors/base.py"
    src = p.read_text()
    p.write_text(src.replace("def normalize_frame(df: pd.DataFrame)",
                             "def normalize_frame(df: pd.DataFrame, _planted=None)", 1))
    assert p.read_text() != src
    assert fingerprint(tmp_path) != base, "a reader edit kept the fingerprint"
    p.write_text(src + "\n\ndef _not_the_reader():\n    return 1\n")
    assert fingerprint(tmp_path) == base, "code the reader never reaches changed it"
    p.write_text(src.replace('"""The one load rule after', '"""A planted word. The one load rule '
                                                           'after', 1))
    assert p.read_text() != src and fingerprint(tmp_path) == base, "a reader's docstring changed it"
    p.write_text(src)
    lock = tmp_path / "uv.lock"
    lock.write_text(lock.read_text().replace('name = "pandas"\nversion = "',
                                             'name = "pandas"\nversion = "9', 1))
    assert fingerprint(tmp_path) != base, "a parser bump kept the fingerprint"
