# Retro of Part 6c-fixes-1b-v-1 (2026-12-09)

Seven environment fixes from the 1b-v-1 retro (ledger P58-95..99, D1-59 recurrence 9). No product
code changed (scripts/, tests/, docs/, .gitignore): the proof is each fix's test, red first, and the
gate's own mutation numbers in the baseline note (`docs/baselines/phase5_8c.md` → "Part 6c-fixes-1b-v-1
retro").

## Tests changed
- `tests/test_evidence.py::test_the_ci_command_refuses_each_plant_by_its_kind` (deleted): moved to tests/test_evidence_history.py (it clones the repo: SOURCE_GUARDS) with one call added, `_summary(...)`, which writes each plant's result to GitHub's step summary (P58-99); its plants and assertions are unchanged
- `tests/test_evidence.py::<module>` (module changed): the module lost `CI_COMMAND` and the `CI_STEPS` import, which moved with the canary; nothing the remaining tests compare changed
