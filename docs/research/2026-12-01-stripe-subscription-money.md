# Stripe: a subscription item's money (5.8c Part 6a, review M2)

Primary source: Stripe API reference, read 2026-12-01.

- **Subscription `currency`**: "Three-letter ISO currency code, in lowercase."
  (https://docs.stripe.com/api/subscriptions/object). The subscription item has no currency of its
  own; its `price` is "The price the customer is subscribed to"
  (https://docs.stripe.com/api/subscription_items/object).
- **Price `currency_options`**: "Prices defined in each available currency option." Marked
  *includable*: "not returned by default; request it with the `expand` request parameter". Each
  entry holds `unit_amount` and `unit_amount_decimal` ("Only set if `billing_scheme=per_unit`"),
  `tiers`, `tax_behavior`, `custom_unit_amount` (https://docs.stripe.com/api/prices/object).
- **Expand depth**: "Expansions have a maximum depth of four levels"
  (https://docs.stripe.com/expand). `data.items.data.price.currency_options` is five, so it can't
  be expanded from the subscriptions list; `GET /v1/prices/{id}?expand[]=currency_options` can.
- **`billing_scheme`**: `per_unit` (an amount in `unit_amount` or `unit_amount_decimal`) or
  `tiered` (computed from `tiers` and `tiers_mode`; `tiers` is includable too). `unit_amount` is
  "Only set if `billing_scheme=per_unit`"; `unit_amount_decimal` is "a decimal string with at most
  12 decimal places", in the smallest currency unit.

**What the import does with it** (`connectors/imports.py::item_money`): the subscription's
currency; the amount from that currency's `currency_options` entry (fetched once per price, only
when the price's own currency differs), else the price's own; `unit_amount_decimal` read exactly;
a non-`per_unit` price has no amount, and the table's note says how many items (never a silent 0).

Not verified against a live account: the recorded test account holds only same-currency per-unit
prices. A key without Prices read fails the table as "can't read Prices" (said), and the key test
does not check it in advance (only needed for a multi-currency price).
