"""The sandbox's JSON line is parsed in the API process (agents/analysis_agent.py), so it is
bounded where it is produced (r2b: the parser allow list found it with no bound of ours)."""
from sandbox import executor


def test_the_last_stdout_line_is_the_output_when_it_is_json():
    assert executor._output_json('log\n{"a": 1}\n') == '{"a": 1}'
    assert executor._output_json("log\n[1]") == "[1]"
    assert executor._output_json("log\ndone") is None
    assert executor._output_json("") is None


def test_a_json_line_past_the_cap_is_no_output():
    """Past the cap the analysis takes its "no JSON output" path; a real finding's line was
    9,852 characters at most (recorded runs), the cap 1 MiB."""
    at = "[" + "1" * (executor._MAX_OUTPUT_JSON - 2) + "]"
    assert executor._output_json("x\n" + at) == at
    assert executor._output_json("x\n" + at + " \n") == at   # stripped, as before
    assert executor._output_json("x\n[1" + at[1:]) is None
