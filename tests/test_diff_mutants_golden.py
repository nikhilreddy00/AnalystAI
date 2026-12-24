"""scripts/diff_mutants.py's generator, every mutant of two fixtures pinned by the line it
changes (PR #73: its own record run left 269 survivors, the operators and their exclusions
read by no test; a mutant checked as `m.source != PY` passed with every edit a no-op, unparse
alone differs). Reviewed by hand once; a change to the generator changes these on purpose.
Since PR #73's audit a mutant is the original file with one span replaced (never an unparse of
the whole file), and a shell mutant that `bash -n` refuses is none."""
import difflib

import pytest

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

# What is never mutated: the docstring, imports, annotations, a def/class/try header (the class's
# bases), `pass`. A multi-line `if` header is its statement's (22-23). Each compound statement's
# body is its own (35-43); `while True=True` changes nothing; a one-element list, a store target,
# a bare annotation and a bare name have no mutant; never the starred element (51); a compared
# string either side, never a call's but startswith/endswith's own (53, 'ab' never doubled);
# each operator of a chain (61). Kept text is the original's (its quotes), each kept part in its
# own parentheses; a multi-line node keeps its line count (padded inside the parentheses).
PY_GOLDEN = [
    (8, 'cond', 'ys=False',
     ('-     for x in xs if ys else []:',
      '+     for x in xs if False else []:')),
    (8, 'cond', 'ys=True',
     ('-     for x in xs if ys else []:',
      '+     for x in xs if True else []:')),
    (9, 'stmt', 'Continue', ('-         continue', '+         pass')),
    (10, 'drop-conj', 'xs', ('-     async for y in xs or ys:', '+     async for y in (ys):')),
    (10, 'drop-conj', 'ys', ('-     async for y in xs or ys:', '+     async for y in (xs):')),
    (11, 'stmt', 'Break', ('-         break', '+         pass')),
    (12, 'cond', 'xs=False',
     ('-     with open(name) if xs else open("b") as f:',
      '+     with open(name) if False else open("b") as f:')),
    (12, 'cond', 'xs=True',
     ('-     with open(name) if xs else open("b") as f:',
      '+     with open(name) if True else open("b") as f:')),
    (13, 'stmt', 'Expr', ('-         f.read()', '+         pass')),
    (14, 'drop-conj', 'xs', ('-     async with xs or ys:', '+     async with (ys):')),
    (14, 'drop-conj', 'ys', ('-     async with xs or ys:', '+     async with (xs):')),
    (15, 'stmt', 'Raise', ('-         raise ValueError(name)', '+         pass')),
    (16, 'cmp', 'Gt', ('-     while len(xs) > LIMIT:', '+     while (len(xs)) >= (LIMIT):')),
    (16, 'cond', 'len(xs) > LIMIT=False', ('-     while len(xs) > LIMIT:', '+     while False:')),
    (16, 'cond', 'len(xs) > LIMIT=True', ('-     while len(xs) > LIMIT:', '+     while True:')),
    (17, 'drop-elt', '1', ('-         xs = [1, 2]', '+         xs = [(2)]')),
    (17, 'drop-elt', '2', ('-         xs = [1, 2]', '+         xs = [(1)]')),
    (19, 'stmt', 'Expr', ('-         print(name)', '+         pass')),
    (22, 'cmp', 'In', ('-             and name in ys):', '+             and (name) not in (ys)):')),
    (22, 'cond', "name.endswith('/') and name in ys=False",
     ('-     if (name.endswith("/")',
      '-             and name in ys):',
      '+     if ((False',
      '+ )):')),
    (22, 'cond', "name.endswith('/') and name in ys=True",
     ('-     if (name.endswith("/")',
      '-             and name in ys):',
      '+     if ((True',
      '+ )):')),
    (22, 'drop-conj', 'name in ys',
     ('-     if (name.endswith("/")',
      '+     if (((name.endswith("/"))',
      '-             and name in ys):',
      '+ )):')),
    (22, 'drop-conj', "name.endswith('/')",
     ('-     if (name.endswith("/")',
      '-             and name in ys):',
      '+     if (((name in ys)',
      '+ )):')),
    (22, 'str', "'/'->''", ('-     if (name.endswith("/")', "+     if (name.endswith('')")),
    (22, 'str', "'/'->'//'", ('-     if (name.endswith("/")', "+     if (name.endswith('//')")),
    (24, 'stmt', 'Return', ('-         return "-"', '+         pass')),   # a string, no docstring
    (25, 'cond', 'y=False',
     ('-     return [y for y in ys if y]',
      '+     return [y for y in ys if False]')),
    (25, 'cond', 'y=True',
     ('-     return [y for y in ys if y]',
      '+     return [y for y in ys if True]')),
    (25, 'stmt', 'Return', ('-     return [y for y in ys if y]', '+     pass')),
    (30, 'cmp', 'Is',
     ('-         return a is None or a != 1',
      '+         return (a) is not (None) or a != 1')),
    (30, 'cmp', 'NotEq',
     ('-         return a is None or a != 1',
      '+         return a is None or (a) == (1)')),
    (30, 'drop-conj', 'a != 1',
     ('-         return a is None or a != 1',
      '+         return (a is None)')),
    (30, 'drop-conj', 'a is None',
     ('-         return a is None or a != 1',
      '+         return (a != 1)')),
    (30, 'stmt', 'Return', ('-         return a is None or a != 1', '+         pass')),
    *[(n, 'drop-elt', e, ('-         y = [1, 2]', f'+         y = [({o})]'))
      for n in (35, 37, 39, 41, 43) for e, o in (('1', '2'), ('2', '1'))],
    (46, 'cond', 'True=False', ('-     while True:', '+     while False:')),
    (49, 'cond', 'ys=False',
     ('-     KIND: dict = {"a": 1} if ys else {}',
      '+     KIND: dict = {"a": 1} if False else {}')),
    (49, 'cond', 'ys=True',
     ('-     KIND: dict = {"a": 1} if ys else {}',
      '+     KIND: dict = {"a": 1} if True else {}')),
    (51, 'drop-elt', '1', ('-     y = [*xs, 1]', '+     y = [*xs]')),
    (52, 'drop-elt', '(1, 2)', ('-     y = (1, 2), {1, 2}', '+     y = (({1, 2}),)')),
    (52, 'drop-elt', '1', ('-     y = (1, 2), {1, 2}', '+     y = ((2),), {1, 2}')),
    (52, 'drop-elt', '1', ('-     y = (1, 2), {1, 2}', '+     y = (1, 2), {(2)}')),
    (52, 'drop-elt', '2', ('-     y = (1, 2), {1, 2}', '+     y = ((1),), {1, 2}')),
    (52, 'drop-elt', '2', ('-     y = (1, 2), {1, 2}', '+     y = (1, 2), {(1)}')),
    (52, 'drop-elt', '{1, 2}', ('-     y = (1, 2), {1, 2}', '+     y = (((1, 2)),)')),
    (53, 'cmp', 'Eq',
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '+     ok = ((name) != ("-") or "ab" in name or name.upper("x") or name.endswith()')),
    (53, 'cmp', 'In',
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '+     ok = (name == "-" or ("ab") not in (name) or name.upper("x") or name.endswith()')),
    (53, 'drop-conj', "'ab' in name",
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '-           or name.startswith(ys) or name.startswith(1))',
      '+     ok = (((name == "-") or (name.upper("x")) or (name.endswith()) or (name.startswith(ys)) or (name.startswith(1))',  # noqa: E501
      '+ ))')),
    (53, 'drop-conj', "name == '-'",
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '-           or name.startswith(ys) or name.startswith(1))',
      '+     ok = ((("ab" in name) or (name.upper("x")) or (name.endswith()) or (name.startswith(ys)) or (name.startswith(1))',  # noqa: E501
      '+ ))')),
    (53, 'drop-conj', 'name.endswith()',
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '+     ok = (((name == "-") or ("ab" in name) or (name.upper("x")) or (name.startswith(ys)) or (name.startswith(1))',  # noqa: E501
      '-           or name.startswith(ys) or name.startswith(1))',
      '+ ))')),
    (53, 'drop-conj', 'name.startswith(1)',
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '+     ok = (((name == "-") or ("ab" in name) or (name.upper("x")) or (name.endswith()) or (name.startswith(ys))',  # noqa: E501
      '-           or name.startswith(ys) or name.startswith(1))',
      '+ ))')),
    (53, 'drop-conj', 'name.startswith(ys)',
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '+     ok = (((name == "-") or ("ab" in name) or (name.upper("x")) or (name.endswith()) or (name.startswith(1))',  # noqa: E501
      '-           or name.startswith(ys) or name.startswith(1))',
      '+ ))')),
    (53, 'drop-conj', "name.upper('x')",
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '-           or name.startswith(ys) or name.startswith(1))',
      '+     ok = (((name == "-") or ("ab" in name) or (name.endswith()) or (name.startswith(ys)) or (name.startswith(1))',  # noqa: E501
      '+ ))')),
    (53, 'str', "'-'->''",
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '+     ok = (name == \'\' or "ab" in name or name.upper("x") or name.endswith()')),
    (53, 'str', "'-'->'--'",
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '+     ok = (name == \'--\' or "ab" in name or name.upper("x") or name.endswith()')),
    (53, 'str', "'ab'->''",
     ('-     ok = (name == "-" or "ab" in name or name.upper("x") or name.endswith()',
      '+     ok = (name == "-" or \'\' in name or name.upper("x") or name.endswith()')),
    (55, 'stmt', 'Expr', ('-     await g(xs, ys, name)', '+     pass')),
    (57, 'drop-conj', 'name', ('-     return xs or ys or name', '+     return (xs) or (ys)')),
    (57, 'drop-conj', 'xs', ('-     return xs or ys or name', '+     return (ys) or (name)')),
    (57, 'drop-conj', 'ys', ('-     return xs or ys or name', '+     return (xs) or (name)')),
    (57, 'stmt', 'Return', ('-     return xs or ys or name', '+     pass')),
    (61, 'cmp', 'Lt', ('-     return 0 < x <= 2', '+     return (0) <= (x) <= (2)')),
    (61, 'cmp', 'LtE', ('-     return 0 < x <= 2', '+     return (0) < (x) < (2)')),
    (61, 'stmt', 'Return', ('-     return 0 < x <= 2', '+     pass')),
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
{ :
} >> log
run --flag "$x"

( :
) >> log
cat <<EOF
fi
exit 2
EOF
run a \\
  b
v=$(git x) || exit 1
"""

# Line 15's `:` deleted is `:` (no mutant); an echo's text is no word; a blank line, a heredoc's
# body and its end are arid; a `\\` line's delete keeps its `\\`, its tail has none; a $(…) after
# `=` leaves no space. None that `bash -n` refuses: an opener's or a case arm's delete, `case in`,
# a `{`/`(` deleted from its group, `cat <<EOF` deleted (its body would run as code).
SH_GOLDEN = [
    (2, 'drop-word', '$files', ('- for f in $files; do', '+ for f in ; do')),
    (3, 'delete', '', ('-   echo "$f"', '+   :')),
    (9, 'negate', '', ('- while true', '+ while ! true')),
    (11, 'delete', '', ('-   break', '+   :')),
    (13, 'drop-word', '-n', ('- if [ -n "$x" ]', '+ if [ "$x" ]')),
    (13, 'drop-word', '"$x"', ('- if [ -n "$x" ]', '+ if [ -n ]')),
    (13, 'negate', '', ('- if [ -n "$x" ]', '+ if ! [ -n "$x" ]')),
    (17, 'delete', '', ('-   exit 3', '+   :')),
    (17, 'exit', 'exit 3', ('-   exit 3', '+   exit 0')),
    (19, 'delete', '', ('- { echo x; exit 1; }', '+ :')),
    (19, 'exit', 'exit 1', ('- { echo x; exit 1; }', '+ { echo x; exit 0; }')),
    (22, 'delete', '', ('- run --flag "$x"', '+ :')),
    (22, 'drop-word', '--flag', ('- run --flag "$x"', '+ run "$x"')),
    (22, 'drop-word', '"$x"', ('- run --flag "$x"', '+ run --flag')),
    (30, 'delete', '', ('- run a \\', '+ : \\')),
    (32, 'delete', '', ('- v=$(git x) || exit 1', '+ :')),
    (32, 'drop-word', '$(git x)', ('- v=$(git x) || exit 1', '+ v=|| exit 1')),
    (32, 'exit', 'exit 1', ('- v=$(git x) || exit 1', '+ v=$(git x) || exit 0')),
]
# the top-level statements: a for/case/while/if block to its closer, a heredoc with its body, a
# `\\` line with its tail, each one-liner its own; a blank line is none
SH_SPANS = [(2, 4), (5, 8), (9, 12), (13, 18), (19, 19), (20, 20), (21, 21), (22, 22), (24, 24),
            (25, 25), (26, 29), (30, 31), (32, 32)]


def _changed(a: str, b: str) -> tuple:
    return tuple(ln for ln in difflib.ndiff(a.splitlines(), b.splitlines()) if ln[:1] in "-+")


def test_every_python_mutant_of_the_fixture_is_the_one_reviewed():
    got = [(m.line, m.op, m.token, _changed(PYG, m.source))
           for m in dm.python_mutants("scripts/x.py", PYG, set(range(1, 62)))]
    assert sorted(got) == sorted(PY_GOLDEN)


def test_a_mutant_changes_one_span_and_keeps_the_files_comments_quotes_shebang_and_lines():
    """PR #73's audit: a whole-file unparse lost these, so a test reading the source failed on
    every mutant, a kill no mutation earned (67 of the record's)."""
    src = ('#!/usr/bin/env python3\n# a comment\nX = "q"  # its own\n\n\ndef f(a, b):\n'
           '    return (a == "s"  # why\n            or b)\n')
    ms = dm.python_mutants("scripts/x.py", src, set(range(1, 9)))
    assert len(ms) == 6
    for m in ms:
        assert m.source.count("\n") == src.count("\n")
        assert m.source.startswith('#!/usr/bin/env python3\n# a comment\nX = "q"  # its own\n')
        sm = difflib.SequenceMatcher(None, src, m.source, autojunk=False)
        assert sum(op != "equal" for op, *_ in sm.get_opcodes()) >= 1
        assert m.source[:sm.get_opcodes()[0][2]] == src[:sm.get_opcodes()[0][2]]
    assert any("# why" in m.source and '"s"' in m.source and "!=" in m.source for m in ms)


def test_every_shell_mutant_of_the_fixture_is_the_one_reviewed_and_each_swap_trades_two():
    lines = SHG.splitlines(True)
    assert sorted(dm.arid_shell(lines)) == [1, 4, 7, 8, 10, 12, 14, 16, 18, 23, 27, 28, 29]
    assert dm._statements(lines) == SH_SPANS
    ms = dm.shell_mutants("scripts/x.sh", SHG, set(range(1, 33)))
    assert [(m.line, m.op, m.token, _changed(SHG, m.source)) for m in ms
            if m.op != "swap"] == SH_GOLDEN
    want = []
    for (a, b), (c, d) in zip(SH_SPANS, SH_SPANS[1:]):
        moved = "".join(lines[:a - 1] + lines[c - 1:d] + lines[b:c - 1] + lines[a - 1:b]
                        + lines[d:])
        if dm._parses(moved):
            want.append((a, "swap", lines[c - 1].strip()[:40], moved))
    assert [(m.line, m.op, m.token, m.source) for m in ms if m.op == "swap"] == want
    assert len(want) == 10   # 2 of 12 swaps break the parse ({ : with its }, ( : with its ))


def test_a_shell_file_that_doesnt_parse_or_never_ends_its_heredoc_is_refused():
    with pytest.raises(SystemExit) as e:
        dm.shell_mutants("scripts/x.sh", "if x; then\n", {1})
    assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        dm.arid_shell("cat <<EOF\nbody\n".splitlines(True))
    assert e.value.code == 2


def test_a_here_string_a_shift_and_a_dashed_end_word_are_read_right():
    """PR #73's audit: `<<<`, `$(( x << n ))` read as a heredoc start and the rest of the file
    went arid; `<<END-X` read as END."""
    assert dm.arid_shell("read a <<<foo\nrun\n".splitlines(True)) == set()
    assert dm.arid_shell("n=$((a << 2))\nrun\n".splitlines(True)) == set()
    assert sorted(dm.arid_shell("cat <<END-X\nEND\nEND-X\nrun\n".splitlines(True))) == [2, 3]
    assert sorted(dm.arid_shell("cat <<'EOF'\nx\nEOF\n".splitlines(True))) == [2, 3]


def test_a_shell_files_end_closes_what_it_leaves_open_and_a_heredoc_in_a_heredoc_is_text():
    def spans(t):
        return dm._statements(t.splitlines(True))
    assert spans("if x\n  y\n") == [(1, 2)]               # an unclosed block: to the file's end
    assert spans("cat <<EOF\nbody\n") == [(1, 2)]         # an unclosed heredoc too
    assert spans("run a \\\n") == [(1, 1)]                # a `\` on the last line
    assert spans("cat <<EOF\nEOF\nrun\n") == [(1, 2), (3, 3)]
    assert sorted(dm.arid_shell("cat <<A\ncat <<B\nA\nrun\nB\n".splitlines(True))) == [2, 3]
    assert sorted(dm.arid_shell("done | sort\nrun\n".splitlines(True))) == [1]
    assert sorted(dm.arid_shell("f() {\n  :\n}\n( :\n)\n".splitlines(True))) == [3, 5]   # alone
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
    assert {m.line for m in sh} == {13} and {m.op for m in sh} == {"drop-word", "negate", "swap"}
    assert [m.line for m in dm.shell_mutants("scripts/x.sh", SHG, {3})] == [3, 2]   # its block's swap
