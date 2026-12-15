# Part 6c-fixes-1b-3b-2-3a: proof (2026-12-14, branch `5.8c-1b-3b-2-3`, the Mac + AWS, $0 + the mutation record)

A refresh keeps rows, not the vendor's objects, one table at a time, under a bytes budget per
table. Red at each test commit and green after, the review round's included: [red.txt](red.txt).
13 plants, all caught, each for the reason it names: [plants.txt](plants.txt). Not run here
(1b-3b-2-3b, colima): the Linux remeasure at ROW_CAP (1 and 4 at once), `MAX_REFRESHES` and api's
`mem_limit`, the read gate's xfails, and the start-up sweep of claims an earlier process left.

## 1. One Stripe refresh's memory, before and after (the Mac)

[mac.txt](mac.txt), driver [harness/mac_measure.py.txt](harness/mac_measure.py.txt) (the
1b-3b-2-2 harness's fake Stripe under the production client, a fresh process per scenario, peak
RSS over idle):

| rows a table | shape | main | this branch |
|---|---|---|---|
| 2,000 | real | +76 MiB | **+19 MiB** |
| 2,000 | padded (Stripe's metadata maximum) | ×3.3 (1b-3b-2-2) | +155 MiB |
| 10,000 | padded | +1,869 MiB | **+232 MiB** |
| 100,000 (ROW_CAP) | real | +3,245 MiB | **+321 MiB** |
| 100,000 (ROW_CAP) | padded | — | **+508 MiB** |

Padding no longer multiplies the memory (×1.6 of real at ROW_CAP, where main's whole objects
scaled with it). Held bytes a row: invoices 1,997 B, subscriptions 1,657 B, Shopify orders 2,030 B
(recorded). `TABLE_BYTES = 2**30` is provisional: ROW_CAP × 2,030 B × 4 headroom; 1b-3b-2-3b
sets it with api's limit from the host.

## 2. The budget's refusal, in words

[budget.txt](budget.txt), driver [harness/budget_card.py.txt](harness/budget_card.py.txt): a
refresh over the fake Stripe at `TABLE_BYTES` = 1 MiB files nothing, keeps each table's last good
copy, and the card says "Stripe's Invoices hold more than this server imports at once, so this
table wasn't updated; the last good copy is kept." The "Or import the last 12 months only." hint
appears only for an import not already on the last 12 months (a review-round fix: the deadline's
words had the same gap).

## 3. Mutation record (AWS)

See the Part note's "Gates:" line (functions recorded in `docs/mutation/gate.json`).

## Tests changed

- `tests/test_import_answers.py::_shopify_frame` (body changed): the fetcher now needs the table's projection; the frame is built from `SHOPIFY_ORDERS.rows(...)` (the refresh's own path: projected and under the budget) in place of `_shopify_orders(...)` without one. Same frame.
- `tests/test_import_engine.py::<module>` (module changed): additions only: the 1b-3b-2-3 section's constant `_PAD`, helpers (`_padded_sub`, `_padded_inv`, `_shop_order`, `_import_rec`, `_vendor_at`, `_held_most`) and the `_Held` store for the new tests. No existing test or helper is rebound.
- `tests/test_import_engine.py::<module>` (module skip): nothing skips: the new `_Held` class (a fake store recording `save_refresh`) has methods that `return`, which the gate reads as a possible exit at module level. No `skip`, `xfail` or `pytestmark` is added.
- `tests/test_import_shopify.py::_orders` (body changed): passes the new required `project` and `charge` arguments as identity (`_record`) and no budget (`_free`), so its callers keep asserting the fetcher's records exactly as before.
- `tests/test_import_shopify.py::test_a_graphql_internal_error_is_asked_once_more_then_said_as_shopify` (body changed): the same identity `_record` and `_free` passed to `fetch`; the assertions are unchanged.
- `tests/test_import_shopify.py::test_a_partial_refund_takes_off_its_lines_never_its_shipping_or_tax` (body changed): `_orders` → `_rows` because `frame()` now takes the table's rows (`Row`), not the fetcher's records. Stronger: the frame comes from the refresh's own projection.
- `tests/test_import_shopify.py::test_a_refunds_lines_are_paged_and_a_refund_of_shipping_only_takes_off_nothing` (body changed): `_orders` → `_rows`, as above (frame over rows).
- `tests/test_import_shopify.py::test_a_return_with_no_money_refunded_still_takes_its_line_off` (body changed): `_orders` → `_rows`, as above.
- `tests/test_import_shopify.py::test_a_shop_that_changed_its_currency_sums_money_in_one_and_counts_every_order` (body changed): `_orders` → `_rows`, as above.
- `tests/test_import_shopify.py::test_an_orders_moments_are_in_the_shops_zone_and_its_own_fields_on_its_first_line` (body changed): `_orders` → `_rows`, as above.
- `tests/test_import_shopify.py::test_orders_billed_in_another_currency_are_said_as_converted_by_shopify` (body changed): `_orders` → `_rows`, and `note(records)` → `notes(rows)`: the note now reads each row's kept fact, not the vendor's object. Same expected words.
- `tests/test_import_shopify.py::test_orders_billed_in_another_currency_are_said_as_converted_by_shopify` (check changed): `.note(rows)` → `.notes(rows)` (renamed: `note` is now the table's function over facts, `notes` the method over rows). Same needles, same expected text.
- `tests/test_import_stripe.py::_fetch` (body changed): passes identity `_record` and `_free` (no budget) for the new required arguments; its callers assert the fetcher's records as before.
- `tests/test_import_stripe.py::test_a_key_that_cant_read_prices_leaves_only_those_amounts_blank_and_says_why` (body changed): `_fetch` → `_rows` (frame over rows, the refresh's own path).
- `tests/test_import_stripe.py::test_a_key_that_cant_read_prices_leaves_only_those_amounts_blank_and_says_why` (check changed): `.note(rows)` → `.notes(rows)`, the rename above. Same needle.
- `tests/test_import_stripe.py::test_a_price_below_a_cent_is_read_exactly_from_its_decimal` (body changed): `_fetch` → `_rows` (frame over rows).
- `tests/test_import_stripe.py::test_a_subscription_billed_in_another_currency_reads_that_currencys_amount` (body changed): `_fetch` → `_rows` (frame over rows).
- `tests/test_import_stripe.py::test_a_tiered_price_has_no_amount_and_says_so` (body changed): `_fetch` → `_rows` (frame over rows).
- `tests/test_import_stripe.py::test_a_tiered_price_has_no_amount_and_says_so` (check changed): `.note(...)` → `.notes(...)`, the rename above. Same needle, same `is None` on the rest.
- `tests/test_import_stripe.py::test_an_unvalued_items_note_says_how_many_and_why_in_its_own_words` (check changed): `_unvalued` now reads each row's fact, so the raw items go through `imp._item_fact` (the projection's own function) in a local `unvalued(*rows)`. Same four expected texts.
- `tests/test_import_stripe.py::test_an_unvalued_items_note_says_how_many_and_why_in_its_own_words` (early exit): the `return` is inside the new nested helper `unvalued`, not the test; the test runs all four assertions.
