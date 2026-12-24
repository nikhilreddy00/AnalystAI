# Channels: every way into a guarded function

One section per guarded function, one row per caller. `tests/test_channels.py` compares each
section with the code (`scripts/references.py`): a caller the table doesn't list, or a row no code
backs, fails. Status `✓` names the test(s) that pin the row's guard (checked to exist); `open` is a
known gap, carried as an item in `docs/handoff/phase5_8c.md` until it has a test.

Why a living file and not a table per plan (Part 6c-fixes-1b-v-2): each plan's CHANNELS table was
prose, read once; D1-38 (a channel nobody listed) recurred 18 times.

To add a guarded function: a `Guarded:` line naming `path::function`, then the table. A new caller
of a guarded function fails `tests/test_channels.py` until its row is here.

## The reader's child

Guarded: `connectors/csv_connector.py::read_untrusted`

Every read of untrusted bytes runs in a child the OS bounds (6c-fixes-1a-r2a). The guard per caller
is whose read it is (`reading_for`: a request's user, refused in words when the queue is full, or a
background read that waits), 6c-fixes-1b-2's review: a new caller inherited whatever user was set.
1b-3c: a stored upload is passed as its Path (opened in the child, the API holds no bytes while it
waits) and an upload's shape check asks `shape=True` (columns and rows back, never the frame); a
request's read also stops when its client disconnects (`request_receive`, set by
`api/middleware.py::ReadsForRequests`; a background read never listens).

| Caller | Guard | Status | Test |
|---|---|---|---|
| `api/routes/connectors.py::_shape` | an upload or a link: the request's user, a 503 in words when the queue is full; an import's table on refresh: its owner, in the background | ✓ | `tests/test_read_queue.py::test_an_upload_the_queue_cant_take_is_a_503_in_words_before_its_body_is_read`; `tests/test_read_queue.py::test_a_link_the_queue_cant_take_is_a_503_never_a_400`; `tests/test_read_gate.py::test_an_import_refresh_reads_as_its_owner_in_the_background` |
| `api/routes/chat.py::_last_turn_pii` | the dataset switch's earlier upload: the request's user, "try again" when the queue is full | ✓ | `tests/test_read_queue.py::test_a_dataset_switch_the_queue_cant_take_says_try_again_never_start_over` |
| `connectors/csv_connector.py::_read` | a run's upload: the run's user, in the background | ✓ | `tests/test_durable_runs.py::test_a_runs_file_read_is_its_users_background_read` |
| `connectors/api_connector.py::_pages` | a REST source's page (1b-3d-3): parsed in the child with the API's advice, its record count and next link only back; its user is its caller's (a run's), set where the rows above pin it; the API's deadline stopped while it waits its turn | ✓ | `tests/test_connectors_sources.py::test_the_apis_deadline_never_counts_the_readers_queue`; `tests/test_connectors_sources.py::test_a_reader_timeout_is_ours_never_the_apis_slowness` |
| `connectors/api_connector.py::_read` | a REST load's frame (1b-3d-3): every page's bytes, built once in the child under the load's one value budget; its caller's user, as `_pages` | ✓ | `tests/test_connectors_sources.py::test_a_load_split_into_pages_reads_as_one_page`; `tests/test_connectors_sources.py::test_a_loads_own_decoder_counts_the_lists_no_hook_sees` |
| `connectors/sheets_connector.py::_read` | a run's or a live switch's Sheet: read in the child with the Sheets advice; its user is its caller's (a run's, a switch's request), set where the rows above pin it | ✓ | `tests/test_read_minors.py::test_the_sheets_connector_reads_with_the_sheets_advice` |
