# Part 1b-3d-3: proof (2026-12-24, branch `5.8c-1b-3d-3`)

Slice 3 of 1b-3d: a reader version per dataset version with hash-first import refresh (A), and the
REST API source's pages parsed in the reader's child (B). Vendor `get_json` (Stripe, Shopify) keeps
its in-process separator count: out of scope, the user's call (2026-12-24, "REST only").

| item | claim | proof |
|---|---|---|
| A stamp | each dataset version carries the reader version that read its bytes; NULL (stored before 1b-3d-3) is stale; an older reader's bytes are read again and restamped in place (one version per bytes); live, a NULL stamp's re-upload took one read (5.95 s), the next a hash hit (0.12 s) | [live.txt](live.txt), [live_proof.py.txt](live_proof.py.txt) (the harness, kept as text: the reader guards scan every `.py`); plants a1-a5, a10-a11 in [plants.txt](plants.txt) |
| A refresh | an import table whose bytes and reader match its latest is "unchanged" before any read; live, 0.27 s → 0.09 s per table, no turn in the reader's queue | [live.txt](live.txt); plants a6-a9 |
| A version | `READER_VERSION` is pinned to a fingerprint of everything `_read_bytes` reaches (and the parser libraries' versions); a reader edit without a bump fails CI, its message naming the bump | `tests/test_reader_version.py`; plant a12 |
| B child | a REST page is parsed in the reader's child, the frame built once in a final child: any split into pages reads as one page; live, a page under the bound held +665 MB in the parent on main, +141 MB (its bytes) on the branch | [live.txt](live.txt); plants b3, b5, b8; the hypothesis split property |
| B R13 | a colon-heavy REST page loads (main refused it: the separator count read `:` inside strings) | [live.txt](live.txt); plant b2 |
| B deadline | the API's deadline counts the network, never the reader's queue; live, a load behind a 6 s CSV read with a 2 s deadline loaded; the network's time before a read still counts after it, and a deadline spent before a read began is said, never lost (post-green audit) | [live.txt](live.txt); plants b1, p1-p2 |
| B shape | records that aren't objects are the API's shape in words, never json_normalize's TypeError as our bug | plant b4 |
| B cursor | the cursor rules hold through the child (a repeated link stops, a non-link refuses, links followed grow; every next-link form: `next`, `next_url`, `links.next`, a configured key) | plants b6, b7, b9, r5 |
| review | a `links` that isn't an object is no link, never our bug (r1); a reader's TimeoutError is ours, never "the API didn't finish" (r2); the review's test gaps, each pinned (r3-r10); any JSON answer to the child's parsers is a result or the API's refusal, P58-14's class (s1-s2) | plants r1-r10, s1-s2 |
| gate | no gated function changed (base.py and csv_connector.py: docstrings and a module constant only; api_connector.py and session_store.py aren't gated, so the plants are their bar) | `mutation.py --check origin/main` exit 0 |
| audit | the post-green audit's 14 blind holdouts: 9 caught; the 5 survivors (h3, h4, h10, h12, h13) now tested; a reader timeout in the frame's read is ours too | plants p1-p7 |
| all | 40 of 40 plants caught, Postgres halves included | [plants.txt](plants.txt) |

**Deviations from the plan.**
- `read_untrusted`'s `_target` keeps its name (renaming it to `target` touched 32 test call sites
  for no behaviour); its docstring now names the REST parsers as its production use.
- The planned Linux "at-cap R8 page refused as read memory" test was dropped: `MAX_LOAD_BYTES`
  (50 MB) of `[]` builds at most ~25 M lists × 56 B ≈ 1.4 GB in the child, under its 2.5 GiB
  RLIMIT_DATA, so no REST load reaches the child's memory limit; the load's value budget refuses it
  first (`test_the_rest_api_source_counts_what_it_builds`).
- The child import of `api_connector` was measured, not preloaded: a REST page's child read took
  0.185 s median against 0.21 s for a plain read (below the 20 ms threshold).

## Tests changed

- `tests/test_connectors_sources.py::test_a_loads_own_decoder_counts_the_lists_no_hook_sees` (body changed): R8's `[[[]]]` lists are now bounded by the reader child's limits, not a separator count (R13), so the 30-record page loads. The objects built still count against the load's budget, read in the parent: a 121-value page under a 100 budget is still refused "more than 100 values".
- `tests/test_import_engine.py::test_our_reader_refusing_our_file_or_a_vanished_dataset_is_said_as_ours` (body changed): patches `route._shape` instead of `readable_file`, which hash-first deleted (`_file_table` now hashes, asks the store, then calls `_shape` itself). Same refusal, same checks.
- `tests/test_import_stripe.py::test_a_refused_filing_is_logged_never_silent` (body changed): patches `route._shape` (`readable_file` deleted), and passes a store stub whose `import_unchanged` says no, since hash-first asks the store before the read; with `None` as the store the read was never reached.
- `tests/test_import_stripe.py::test_a_refused_filing_is_logged_never_silent` (early exit): the `return False` is the stub's `import_unchanged`, not the test's: the test still runs to its log checks.
- `tests/test_imports_store.py::test_an_upload_never_lands_in_an_imports_dataset` (body changed): passes `reader_version=1`, a required keyword now.
- `tests/test_imports_store.py::test_an_upload_never_lands_in_an_imports_dataset` (check changed): adds a check: an upload's dataset is never an import's "unchanged" either (`import_unchanged`). Nothing removed.
- `tests/test_imports_store.py::test_versions_move_forward_and_nothing_new_is_the_latest_only` (body changed): passes `reader_version=1` (required). Same checks.
- `tests/test_one_definition.py::<module>` (module changed): `_CURSOR_CHECKS` names `_page_target`, the REST page parser that now holds the one cursor rule (it moved there from `_pages`).
- `tests/test_one_definition.py::_unchecked_paging` (body changed): counts `partial(<name>, …)` as a call of `<name>`: the REST source passes its page parser to the child as a partial, and without this the guard read the cursor rule as never called.
- `tests/test_parser_bounds.py::test_the_rest_api_source_counts_what_it_builds` (body changed): calls the child's two parsers in-process (`_page_target`, `_load_target`; `_page` is gone), so mutmut measures them (P58-137).
- `tests/test_parser_bounds.py::test_the_rest_api_source_counts_what_it_builds` (check changed): the exact bound is pinned again, as main's 49-at-98 pinned it (100 objects read, 101 refused; the post-green audit found the first rewrite's 60 left it unpinned: without the separator count, `{}` is one value, not two); `{}`×200 and 60 nested objects are still refused "more than 100 values"; R8's `[[[]]]`×30 now reads (30 records: the child's limits bound it, R13); adds a check of one budget across two pages, and of the record cap cutting before the frame is built.
- `tests/test_parser_bounds.py::test_the_rest_api_source_counts_what_it_builds` (check removed): main's `len(page(...)[0]) == 49` ("98 values: at the bound") is gone with `_page` and the separator count (each `{}` counted as two). Its meaning, the exact bound, is the new `page(empties(100))` read and `empties(101)` refused.
- `tests/test_parser_bounds.py::test_the_rest_api_source_counts_what_it_builds` (early exit): the `return`s are the nested helpers `page` and `too_many`, not the test's.
- `tests/test_connectors_sources.py::<module>` (module changed): imports hypothesis's `HealthCheck` and `settings` and base's `normalize_frame` for the new properties, and adds `_JSON`, the strategy of any JSON answer (the keys the parsers read included) that P58-14's class test draws from. No existing test changed by it.
- `tests/test_reader_refusals.py::test_json_nested_past_the_parsers_depth_is_said_as_not_json` (check changed): calls the REST page parser that runs in the child (`_page_target`; `_page` is gone) in-process. JSON nested past the depth is still refused as not JSON, now asserted in the API's words: an IngestionError, where `_page` let the raw JSONDecodeError out for `_read` to type. The vendor half (`get_json`) is unchanged.
- `tests/test_reader_guards.py::<module>` (module changed): `_BOUNDS`'s REST rows name where each bound now lives, `_page_target`/`_load_target`'s `bounded_json` and `_load_target`'s `json_normalize`, "in the reader's child"; the rows they replace named the deleted `_page`.
- `tests/test_workspace_store.py::_upload` (body changed): passes `reader_version` (default 1, a parameter so the stale-stamp tests can pass another), now required; and `rows` (default 10, as before), so a restamp's row count can change (test review).
- `tests/test_workspace_store.py::test_a_delete_waits_for_an_import_table_being_filed` (body changed): passes `reader_version=1` (required). Same checks.
- `tests/test_workspace_store.py::test_a_delete_waits_for_an_upload_being_placed` (body changed): passes `reader_version=1` (required). Same checks.
- `tests/test_workspace_store.py::test_existing_upload_finds_what_register_upload_would_dedup_to_and_nothing_else` (body changed): passes `reader_version=1` (required). Same checks.
- `tests/test_workspace_store.py::test_purge_never_deletes_a_file_outside_the_users_uploads` (body changed): passes `reader_version=1` (required). Same checks.
