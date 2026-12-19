"""Part 2-tools, item 4b (D1-38): who reads a field, from the AST of every product file, never a
regex over a hand list of files (test_one_definition's SHARED)."""
import subprocess
import sys

from scripts.references import ROOT, readers

FILES = {
    # outside SHARED (agents, guardrails, domain_pack): the regex never read connectors/
    # a store (line 2) is no read
    "connectors/x.py": "def a(spell):\n    spell.ended = None\n    return spell.ended\n",
    # split across lines: a line regex for `roles["order_id"]` misses it
    "api/y.py": 'def b(ctx):\n    return ctx.roles[\n        "order_id"]\n',
    "orchestrator/z.py": 'def c(roles):\n    v = roles.get("order_id")\n    return "order_id" in roles\n',
    "worker/w.py": 'def d(df):\n    return df["order_id"]\n',   # not a read of roles
    # review (2-tools): the regex it replaced read any `…roles` owner, and `in roles.keys()`
    "agents/v.py": 'def e(pack_roles):\n    a = pack_roles["order_id"]\n    return "order_id" in pack_roles.keys()\n',
    "tests/test_t.py": "def test():\n    x.ended\n",                # tests are no product
    "README.md": "x.ended\n",
}


def test_a_field_is_read_wherever_and_however_it_is_written(tmp_path):
    for path, text in FILES.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    files = list(FILES)
    assert readers("ended", files=files, root=tmp_path) == {("connectors/x.py", "a", 3)}
    assert readers("order_id", "roles", files=files, root=tmp_path) == {
        ("api/y.py", "b", 2), ("orchestrator/z.py", "c", 2), ("orchestrator/z.py", "c", 3),
        ("agents/v.py", "e", 2), ("agents/v.py", "e", 3)}
    assert ("worker/w.py", "d", 2) in readers("order_id", files=files, root=tmp_path)


def test_the_readers_line_is_printed_from_the_ast():
    run = subprocess.run([sys.executable, "scripts/references.py", "readers", "ended"], cwd=ROOT,
                         capture_output=True, text=True, check=True)
    assert run.stdout.startswith("Readers: ") and "domain_pack/spell.py::_ended_undated" in run.stdout
