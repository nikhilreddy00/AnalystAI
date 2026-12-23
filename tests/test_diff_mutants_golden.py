"""scripts/diff_mutants.py's generator, every mutant of two fixtures pinned by the line it
changes (PR #73: its own record run left 269 survivors, the operators and their exclusions
read by no test; a mutant checked as `m.source != PY` passed with every edit a no-op, unparse
alone differs). Reviewed by hand once; a change to the generator changes these on purpose."""
import ast
import difflib

import scripts.diff_mutants as dm

PYG = '''"""Doc."""
import sys
LIMIT: int = 3
KINDS: dict[str, int] = {}


async def g(xs, ys, name):
    for x in xs if ys else []:
        continue
    async for y in xs or ys:
        break
    with open(name) if xs else open("b") as f:
        f.read()
    async with xs or ys:
        raise ValueError(name)
    while len(xs) > LIMIT:
        xs = [1, 2]
    try:
        print(name)
    except ValueError:
        pass
    if (name.endswith("/")
            and name in ys):
        return "-"
    return [y for y in ys if y]


class C(int if LIMIT else object):
    def h(self, a):
        return a is None or a != 1


async def k(name, ys, xs):
    for x in xs:
        y = [1, 2]
    async for x in xs:
        y = [1, 2]
    with name:
        y = [1, 2]
    async with name:
        y = [1, 2]
    try:
        y = [1, 2]
    finally:
        pass
    while True:
        y = [1]
    NAME: str
    KIND: dict = {"a": 1} if ys else {}
    a, b = xs
    y = [*xs, 1]
    y = (1, 2), {1, 2}
    ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()
          or name.startswith(ys) or name.startswith(1))
    await g(xs, ys, name)
    name
    return xs or ys or name


def c(x):
    return 0 < x <= 2
'''

OK = ("     ok = name == '-' or 'ab' in name or name.upper('x') or name.endswith() or "
      "name.startswith(ys) or name.startswith(1)")


def _ok(old: str, new: str) -> tuple:
    return ("-" + OK, "+" + OK.replace(old, new, 1))


# what is never mutated: the docstring, imports, annotations, a def/class/try header (the class's
# bases), `pass`; a multi-line `if` header is its statement's (22-23)
PY_GOLDEN = [
    (8, "cond", "ys=True", ("-     for x in xs if ys else []:", "+     for x in xs if True else []:")),
    (8, "cond", "ys=False", ("-     for x in xs if ys else []:", "+     for x in xs if False else []:")),
    (10, "drop-conj", "xs", ("-     async for y in xs or ys:", "+     async for y in ys:")),
    (10, "drop-conj", "ys", ("-     async for y in xs or ys:", "+     async for y in xs:")),
    (12, "cond", "xs=True", ("-     with open(name) if xs else open('b') as f:",
                             "+     with open(name) if True else open('b') as f:")),
    (12, "cond", "xs=False", ("-     with open(name) if xs else open('b') as f:",
                              "+     with open(name) if False else open('b') as f:")),
    (14, "drop-conj", "xs", ("-     async with xs or ys:", "+     async with ys:")),
    (14, "drop-conj", "ys", ("-     async with xs or ys:", "+     async with xs:")),
    (16, "cond", "len(xs) > LIMIT=True", ("-     while len(xs) > LIMIT:", "+     while True:")),
    (16, "cond", "len(xs) > LIMIT=False", ("-     while len(xs) > LIMIT:", "+     while False:")),
    (16, "cmp", "Gt", ("-     while len(xs) > LIMIT:", "+     while len(xs) >= LIMIT:")),
    (22, "cond", "name.endswith('/') and name in ys=True",
     ("-     if name.endswith('/') and name in ys:", "+     if True:")),
    (22, "cond", "name.endswith('/') and name in ys=False",
     ("-     if name.endswith('/') and name in ys:", "+     if False:")),
    (22, "drop-conj", "name.endswith('/')",
     ("-     if name.endswith('/') and name in ys:", "+     if name in ys:")),
    (22, "drop-conj", "name in ys",
     ("-     if name.endswith('/') and name in ys:", "+     if name.endswith('/'):")),
    (22, "str", "'/'->''",
     ("-     if name.endswith('/') and name in ys:", "+     if name.endswith('') and name in ys:")),
    (22, "str", "'/'->'//'",
     ("-     if name.endswith('/') and name in ys:", "+     if name.endswith('//') and name in ys:")),
    (22, "cmp", "In", ("-     if name.endswith('/') and name in ys:",
                       "+     if name.endswith('/') and name not in ys:")),
    (25, "cond", "y=True", ("-     return [y for y in ys if y]", "+     return [y for y in ys if True]")),
    (25, "cond", "y=False", ("-     return [y for y in ys if y]", "+     return [y for y in ys if False]")),
    (25, "stmt", "Return", ("-     return [y for y in ys if y]", "+     pass")),
    (9, "stmt", "Continue", ("-         continue", "+         pass")),
    (11, "stmt", "Break", ("-         break", "+         pass")),
    (13, "stmt", "Expr", ("-         f.read()", "+         pass")),
    (15, "stmt", "Raise", ("-         raise ValueError(name)", "+         pass")),
    (17, "drop-elt", "1", ("-         xs = [1, 2]", "+         xs = [2]")),
    (17, "drop-elt", "2", ("-         xs = [1, 2]", "+         xs = [1]")),
    (19, "stmt", "Expr", ("-         print(name)", "+         pass")),
    (24, "stmt", "Return", ("-         return '-'", "+         pass")),   # a string, no docstring
    (30, "drop-conj", "a is None", ("-         return a is None or a != 1", "+         return a != 1")),
    (30, "drop-conj", "a != 1", ("-         return a is None or a != 1", "+         return a is None")),
    (30, "cmp", "Is", ("-         return a is None or a != 1",
                       "+         return a is not None or a != 1")),
    (30, "cmp", "NotEq", ("-         return a is None or a != 1",
                          "+         return a is None or a == 1")),
    (30, "stmt", "Return", ("-         return a is None or a != 1", "+         pass")),
    # k(): each compound statement's body is its own (35-43), `while True=True` changes nothing,
    # a one-element list, a store target, a bare annotation and a bare name have no mutant
    *[(n, "drop-elt", e, ("-         y = [1, 2]", f"+         y = [{o}]"))
      for n in (35, 37, 39, 41, 43) for e, o in (("1", "2"), ("2", "1"))],
    (46, "cond", "True=False", ("-     while True:", "+     while False:")),
    (49, "cond", "ys=True", ("-     KIND: dict = {'a': 1} if ys else {}",
                             "+     KIND: dict = {'a': 1} if True else {}")),
    (49, "cond", "ys=False", ("-     KIND: dict = {'a': 1} if ys else {}",
                              "+     KIND: dict = {'a': 1} if False else {}")),
    (51, "drop-elt", "1", ("-     y = [*xs, 1]", "+     y = [*xs]")),   # never the starred one
    (52, "drop-elt", "(1, 2)", ("-     y = ((1, 2), {1, 2})", "+     y = ({1, 2},)")),
    (52, "drop-elt", "{1, 2}", ("-     y = ((1, 2), {1, 2})", "+     y = ((1, 2),)")),
    (52, "drop-elt", "1", ("-     y = ((1, 2), {1, 2})", "+     y = ((2,), {1, 2})")),
    (52, "drop-elt", "2", ("-     y = ((1, 2), {1, 2})", "+     y = ((1,), {1, 2})")),
    (52, "drop-elt", "1", ("-     y = ((1, 2), {1, 2})", "+     y = ((1, 2), {2})")),
    (52, "drop-elt", "2", ("-     y = ((1, 2), {1, 2})", "+     y = ((1, 2), {1})")),
    # a compared string either side; never a call's other than startswith/endswith's own string
    *[(53, op, t, _ok(old, new)) for op, t, old, new in (
        ("drop-conj", "name == '-'", "name == '-' or ", ""),
        ("drop-conj", "'ab' in name", "'ab' in name or ", ""),
        ("drop-conj", "name.upper('x')", "name.upper('x') or ", ""),
        ("drop-conj", "name.endswith()", "name.endswith() or ", ""),
        ("drop-conj", "name.startswith(ys)", "name.startswith(ys) or ", ""),
        ("drop-conj", "name.startswith(1)", " or name.startswith(1)", ""),
        ("cmp", "Eq", "name == '-'", "name != '-'"),
        ("str", "'-'->''", "name == '-'", "name == ''"),
        ("str", "'-'->'--'", "name == '-'", "name == '--'"),
        ("cmp", "In", "'ab' in name", "'ab' not in name"),
        ("str", "'ab'->''", "'ab' in name", "'' in name"))],   # 'ab' is never doubled
    (55, "stmt", "Expr", ("-     await g(xs, ys, name)", "+     pass")),
    (57, "drop-conj", "xs", ("-     return xs or ys or name", "+     return ys or name")),
    (57, "drop-conj", "ys", ("-     return xs or ys or name", "+     return xs or name")),
    (57, "drop-conj", "name", ("-     return xs or ys or name", "+     return xs or ys")),
    (57, "stmt", "Return", ("-     return xs or ys or name", "+     pass")),
    (61, "cmp", "Lt", ("-     return 0 < x <= 2", "+     return 0 <= x <= 2")),   # each of a chain
    (61, "cmp", "LtE", ("-     return 0 < x <= 2", "+     return 0 < x < 2")),
    (61, "stmt", "Return", ("-     return 0 < x <= 2", "+     pass")),
]

SHG = """#!/bin/sh
for f in $files; do
  echo "$f"
done
case "$1" in
  a) echo a
  ;;
esac
while true
do
  break
done
if [ -n "$x" ]
then
  :
else
  exit 3
fi
{ echo x; exit 1; }
} >> log
) >> log
run --flag "$x"

}
)
cat <<EOF
fi
exit 2
EOF
run a \\
  b
v=$(git x) || exit 1
"""

# line 15's `:` deleted is `:` (no mutant); an echo's text is no word; `{ … exit 1; }`, `} >> x`
# and `) >> x` are code, the closers alone are not
SH_GOLDEN = [
    (2, "delete", "", ("- for f in $files; do", "+ :")),
    (2, "drop-word", "$files", ("- for f in $files; do", "+ for f in ; do")),
    (3, "delete", "", ('-   echo "$f"', "+   :")),
    (5, "delete", "", ('- case "$1" in', "+ :")),
    (5, "drop-word", '"$1"', ('- case "$1" in', "+ case in")),
    (6, "delete", "", ("-   a) echo a", "+   :")),
    (9, "delete", "", ("- while true", "+ :")),
    (9, "negate", "", ("- while true", "+ while ! true")),
    (11, "delete", "", ("-   break", "+   :")),
    (13, "delete", "", ('- if [ -n "$x" ]', "+ :")),
    (13, "drop-word", "-n", ('- if [ -n "$x" ]', '+ if [ "$x" ]')),
    (13, "drop-word", '"$x"', ('- if [ -n "$x" ]', "+ if [ -n ]")),
    (13, "negate", "", ('- if [ -n "$x" ]', '+ if ! [ -n "$x" ]')),
    (17, "delete", "", ("-   exit 3", "+   :")),
    (17, "exit", "exit 3", ("-   exit 3", "+   exit 0")),
    (19, "delete", "", ("- { echo x; exit 1; }", "+ :")),
    (19, "exit", "exit 1", ("- { echo x; exit 1; }", "+ { echo x; exit 0; }")),
    (20, "delete", "", ("- } >> log", "+ :")),
    (21, "delete", "", ("- ) >> log", "+ :")),
    (22, "delete", "", ('- run --flag "$x"', "+ :")),
    (22, "drop-word", "--flag", ('- run --flag "$x"', '+ run "$x"')),
    (22, "drop-word", '"$x"', ('- run --flag "$x"', "+ run --flag")),
    # a blank line, `}` and `)` alone, a heredoc's body and its end are arid; a `\` line's delete
    # keeps its `\`, its tail has none; a $(…) after `=` leaves no space
    (26, "delete", "", ("- cat <<EOF", "+ :")),
    (30, "delete", "", ("- run a \\", "+ : \\")),
    (32, "delete", "", ("- v=$(git x) || exit 1", "+ :")),
    (32, "drop-word", "$(git x)", ("- v=$(git x) || exit 1", "+ v=|| exit 1")),
    (32, "exit", "exit 1", ("- v=$(git x) || exit 1", "+ v=$(git x) || exit 0")),
]
# the top-level statements: a for/case/while/if block to its closer, a heredoc with its body, a
# `\` line with its tail, each one-liner its own; a blank line is none
SH_SPANS = [(2, 4), (5, 8), (9, 12), (13, 18), (19, 19), (20, 20), (21, 21), (22, 22), (24, 24),
            (25, 25), (26, 29), (30, 31), (32, 32)]


def _changed(a: str, b: str) -> tuple:
    return tuple(ln for ln in difflib.ndiff(a.splitlines(), b.splitlines()) if ln[:1] in "-+")


def test_every_python_mutant_of_the_fixture_is_the_one_reviewed():
    same = ast.unparse(ast.parse(PYG)) + "\n"
    got = [(m.line, m.op, m.token, _changed(same, m.source))
           for m in dm.python_mutants("scripts/x.py", PYG, set(range(1, 62)))]
    assert sorted(got) == sorted(PY_GOLDEN)   # the walk's order is keyed()'s to pin


def test_every_shell_mutant_of_the_fixture_is_the_one_reviewed_and_each_swap_trades_two():
    lines = SHG.splitlines(True)
    assert sorted(dm.arid_shell(lines)) == [1, 4, 7, 8, 10, 12, 14, 16, 18, 23, 24, 25, 27, 28,
                                             29]
    assert dm._statements(lines) == SH_SPANS
    ms = dm.shell_mutants("scripts/x.sh", SHG, set(range(1, 33)))
    assert [(m.line, m.op, m.token, _changed(SHG, m.source)) for m in ms
            if m.op != "swap"] == SH_GOLDEN
    want = []
    for (a, b), (c, d) in zip(SH_SPANS, SH_SPANS[1:]):
        moved = lines[:a - 1] + lines[c - 1:d] + lines[b:c - 1] + lines[a - 1:b] + lines[d:]
        want.append((a, "swap", lines[c - 1].strip()[:40], "".join(moved)))
    assert [(m.line, m.op, m.token, m.source) for m in ms if m.op == "swap"] == want


def test_a_shell_files_end_closes_what_it_leaves_open_and_a_heredoc_in_a_heredoc_is_text():
    def spans(t):
        return dm._statements(t.splitlines(True))
    assert spans("if x\n  y\n") == [(1, 2)]               # an unclosed block: to the file's end
    assert spans("cat <<EOF\nbody\n") == [(1, 2)]         # an unclosed heredoc too
    assert spans("run a \\\n") == [(1, 1)]                # a `\` on the last line
    assert spans("cat <<EOF\nEOF\nrun\n") == [(1, 2), (3, 3)]
    assert sorted(dm.arid_shell("cat <<A\ncat <<B\nA\nrun\nB\n".splitlines(True))) == [2, 3]
    assert sorted(dm.arid_shell("done | sort\nrun\n".splitlines(True))) == [1]
    # a word just past an echo's $(…) is its text, never a word inside it
    assert [(m.op, m.token) for m in dm.shell_mutants("scripts/x.sh", "echo $(git x)$y\n", {1})
            ] == [("delete", ""), ("drop-word", "$(git x)")]
    # line 1 is no `\` line's tail: the file's last line is no line before it
    ms = dm.shell_mutants("scripts/x.sh", "run a\nrun b \\\n", {1})
    assert [(m.op, m.source) for m in ms] == [("delete", ":\nrun b \\\n"),
                                               ("swap", "run b \\\nrun a\n")]


def test_only_the_changed_lines_are_mutated_and_a_header_line_counts_for_its_statement():
    assert {m.line for m in dm.python_mutants("scripts/x.py", PYG, {23})} == {22}   # `and …` line
    assert {m.line for m in dm.python_mutants("scripts/x.py", PYG, {17, 30})} == {17, 30}
    assert dm.python_mutants("scripts/x.py", PYG, {1, 2, 3, 4, 7, 18, 21, 28, 29}) == []
    sh = dm.shell_mutants("scripts/x.sh", SHG, {13})
    assert {m.line for m in sh} == {13} and {m.op for m in sh} == {"delete", "drop-word",
                                                                    "negate", "swap"}
    assert [m.line for m in dm.shell_mutants("scripts/x.sh", SHG, {3})] == [3, 2]   # its block's swap
