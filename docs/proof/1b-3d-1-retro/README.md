# Part 1b-3d-1 retro: proof (2026-12-21, branch `5.8c-1b-3d-1-retro`)

| item | claim | proof |
|---|---|---|
| 1 | a killed run's worktree folders are swept by the next worktree (a live run's lock keeps its own); Step 0 says the disk short of a record | [live.txt](live.txt), [red.txt](red.txt) |
| 2 | the AWS host gives a branch clone its `main`; `scripts/aws_record.sh` runs a whole record and always terminates the host and revokes only its own ssh rule | [red.txt](red.txt); tests with fake aws/ssh (not run live: it spends) |
| 3 | reviewers read every entry point (CLI flags too) and an empty set | CODING_STANDARDS.md (Readers, Guards) |
| 4 | the post-green audit re-runs every quoted command at HEAD | the audit's memory note (outside the repo) |
| all | 18 of 18 plants caught | [plants.txt](plants.txt) |

No GATED function changed (`mutation.py --check main` exit 0). Item 5 of the retro (the CA temp
file in `sql_connector.py`, GATED) rides slice 2's record (the handoff).
