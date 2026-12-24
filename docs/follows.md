# Which PR each branch follows

Every branch adds one row (anywhere in the table), checked by `scripts/push_checks.py evidence` in
the pre-push hook and CI (Part 6c-fixes-1b-v-1). `scripts/nightly.py` reads it for the revert-or-fix
rate (Tan, "All Code Is Slop (Except Mine)": ~0.5% of PRs reverted; 1b-v-2 prints ours).

Kinds:
- **feature**: planned work, including a planned part that finishes an earlier PR's known list.
- **fix**: repairs what an earlier merged PR got wrong, unknown at its merge (a review, audit, CI or
  nightly found it after).
- **retro**: the earlier PR's retro, a process change.
- **proof**: evidence added for an earlier PR.
- **revert**: undoes it.

Rows up to #47 are backfilled from the merge history (each branch's first and last commit subject),
2026-12-09.

| branch | follows | kind |
|---|---|---|
| 5-7b-1 (#5) | — | feature |
| retro-5-7b-1 (#6) | #5 | retro |
| 5-7b-2a (#7) | — | feature |
| retro-5-7b-2a (#8) | #7 | retro |
| 5-7b-2b (#9) | — | feature |
| 5-7-iot (#17) | — | feature |
| 5-7-iot-review (#18) | #17 | fix |
| retro-domain-7 (#19) | #17 | retro |
| throughput-breaker (#20) | #17 | retro |
| 5-7-logistics (#21) | — | feature |
| 5-7-logistics-followup (#22) | #21 | fix |
| retro-domain8-checks (#23) | #21 | retro |
| d7-19-group-rows (#24) | — | feature |
| d7-19-followup (#25) | #24 | fix |
| retro-d7-19-classes (#26) | #24 | retro |
| phase-5.8a-sources (#27) | — | feature |
| retro-5.8a (#28) | #27 | retro |
| phase-5.8b-sources (#29) | — | feature |
| 5.8b-hardening (#30) | #29 | fix |
| nightly-gitleaks-noise (#31) | #30 | fix |
| retro-5.8b-hardening (#32) | #30 | retro |
| 5.8c-imports (#33) | — | feature |
| 5.8c-part5 (#34) | #33 | fix |
| 5.8c-retro (#35) | #33 | retro |
| 5.8c-parquet-exit (#36) | #33 | fix |
| 5.8c-review-stripe (#37) | — | feature |
| 5.8c-retro-guardrails (#38) | #37 | retro |
| 5.8c-review-shopify (#39) | — | feature |
| 5.8c-6b-retro (#40) | #39 | retro |
| 5.8c-6b-retro-review (#41) | #40 | fix |
| 5.8c-review-uploads (#42) | — | feature |
| 5.8c-6c-fixes-1a-retro (#43) | #42 | retro |
| 5.8c-6c-fixes-1a-r2b (#44) | — | feature |
| 5.8c-6c-fixes-1b-1 (#45) | — | feature |
| 5.8c-6c-fixes-1b-2 (#46) | — | feature |
| 5.8c-verification-part (#47) | #46 | proof |
| 5.8c-1b-v-1 (#48) | — | feature |
| retro-5.8c-1b-v-1 | #48 | retro |
| 5.8c-1b-v-m | — | feature |
| 5.8c-1b-v-2 | — | feature |
| 5.8c-1b-v-2-retro | #51 | retro |
| 5.8c-1b-3a | — | feature |
| 5.8c-1b-3b-1 | — | feature |
| 5.8c-1b-3b-1-guards | #54 | retro |
| 5.8c-1b-3b-2-1 | — | feature |
| 5.8c-1b-3b-2-2 | — | feature |
| 5.8c-1b-3b-2-3 | — | feature |
| 5.8c-1b-3b-2-3-retro | — | retro |
| 5.8c-1b-3b-2-3b | — | feature |
| 5.8c-1b-3b-2-4 | — | feature |
| 5.8c-1b-3b-2-3b-retro | #60 | retro |
| 5.8c-nightly | #54 | fix |
| 5.8c-1b-3b-2-4-retro | #63 | retro |
| 5.8c-1b-3c | — | feature |
| 5.8c-1b-3c-retro | #65 | retro |
| 5.8c-2-tools | #65 | retro |
| 5.8c-2-tools-retro | #67 | retro |
| 5.8c-1b-3d-1 | — | feature |
| 5.8c-1b-3d-1-retro | #69 | retro |
| 5.8c-1b-3d-2 | — | feature |
| 5.8c-1b-3d-2-retro | #71 | retro |
| 5.8c-1b-3d-2-mutants | #72 | fix |
| 5.8c-1b-3d-2-mutants-retro | #73 | retro |
| 5.8c-1b-3d-3 | — | feature |
