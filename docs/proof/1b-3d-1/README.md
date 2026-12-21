# Part 1b-3d-1: proof (2026-12-21, branch `5.8c-1b-3d-1`)

Slice 1 of 1b-3d: the reader's CPU bound at 60 s, and Step 0's checks reading what they mean.

| item | claim | proof |
|---|---|---|
| S1 | `_READ_CPU` is 60 s, held at 2× CI's measured 16.4 s by bounds.json (no record: a module constant changes no function hash) | [red.txt](red.txt), `mutation.py --check main` exit 0 |
| S2 | Step 0 reads the per-test bound on a successful push run, the named bounds on the nightly | [bounds.txt](bounds.txt), [red.txt](red.txt) |
| S3 | one follows-row rule (`ledger.follows_problems`), read on the committed table; the rate prints again | [red.txt](red.txt) |
| S5 | a `--lines` record starts under the stats floor (6 GB, measured 3 GB) and asks 20 GB once it places mutants | [red.txt](red.txt), [record.txt](record.txt) |
| S6 | `scripts/ci_run.py` finds a `pull_request` run for a PR's head, reopens once, touches only an open PR | [red.txt](red.txt); run live on this PR |
| all | 17 of 17 plants caught | [plants.txt](plants.txt) |
| gate | ledger.py's changed functions recorded clean | [record.txt](record.txt) |

## Tests changed

- `tests/test_bounds.py::test_a_bound_under_twice_cis_recorded_call_is_named` (body changed): `over_bound` takes the push run's calls as `every=` (keyword only). The test passes the same calls as both, so its two expected lines are unchanged. The split is pinned by the new tests beside it.
- `tests/test_mutation_script.py::<module>` (module changed): adds `_Reached`, the sentinel the new disk test raises from a stubbed `worktree` to show main got past the first floor.
- `tests/test_nightly.py::<module>` (module changed): nothing removed. The new tests import `ledger.follows_problems` inside their bodies.
