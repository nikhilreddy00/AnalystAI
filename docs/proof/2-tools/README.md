# Part 2-tools: proof (2026-12-19, branch `5.8c-2-tools`)

The gates' hand lists are derived from their source of truth, and the reader's CPU is measured on
CI.

| item | claim | proof |
|---|---|---|
| 1 | `caller_tests` picks only tests whose imports reach the defining module, and never drops a real caller | [callers.txt](callers.txt) |
| 2 | the reader child's CPU for the cell-bound workbook, measured on CI | [read_cpu.txt](read_cpu.txt) |
| 3 | mutmut's copy is every tracked file (`also_copy` deleted) | [red.txt](red.txt) |
| 4a | `SOURCE_GUARDS` derived from what each test runs | [guards.txt](guards.txt) |
| 4b | readers found by AST | [red.txt](red.txt) |
| 5 | bounds named by a measurement file, at 2× headroom | [red.txt](red.txt) |
| 6 | an A/B number printed only beside its A/A control | [red.txt](red.txt) |

## Tests changed
