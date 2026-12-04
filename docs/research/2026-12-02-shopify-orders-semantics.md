# Shopify orders: what the merchant's own reports count (5.8c Part 6b)

Primary sources, read 2026-12-02. The rule this note serves: Shopify's own reports are the book of
record a merchant trusts; the import and the retail pack match them, and say in words where they can't.

## Money and currency (decision D1: shop currency)
- `Order.currencyCode`: "The shop currency when the order was placed."; `presentmentCurrencyCode`:
  "The currency used by the customer when placing the order."
  (https://shopify.dev/docs/api/admin-graphql/2026-10/objects/Order)
- MoneyBag: "The `presentmentMoney` field contains the amount in the customer's selected currency. The
  `shopMoney` field contains the equivalent in the shop's base currency."
  (https://shopify.dev/docs/api/admin-graphql/2026-10/objects/MoneyBag)
- Reports: store currency is "the currency that displays in your reports"; "orders in different
  currencies are converted to your store currency", "based on the currency rate at the time that you
  charge the customer's credit card"; "Until you charge the customer for their order, the converted
  values are estimates." (https://help.shopify.com/en/manual/markets/pricing/exchange-rates)
- Export: the Currency column is "Your store's base currency at the time of the order."
  (https://help.shopify.com/en/manual/fulfillment/managing-orders/exporting-orders)
- "Total sales by currency … breakdown of your sales by customer currency used at the checkout. The
  Total sales column reports the value of the sales in your local currency." (sales report, below)

**So:** `shopMoney` is what the order billed, at the rate Shopify charged it, in the currency of every
Shopify report. The import keeps it; the table's note counts the orders billed in another currency.

## Net sales, reversals, refunds (decision D3: line-item refunds only)
Sales report (https://help.shopify.com/en/manual/reports-and-analytics/shopify-reports/report-types/default-reports/sales-report):
- Gross sales: "product price x quantity (before taxes, shipping, discounts, and sales reversals)".
- Net sales: "gross sales - discounts - sales reversals".
- Sales reversals "include the value of returned products, as well as order cancellations";
  "reversals display as a negative value for the day that they were processed".

Finances report (https://help.shopify.com/en/manual/reports-and-analytics/shopify-reports/report-types/default-reports/finances-report):
- "Refunded shipping charges and their taxes don't display in the Sales reversals column." "They
  display as negative values in the Shipping and Taxes columns."

API: `Order.totalRefundedSet` is every refunded amount (shipping and tax included);
`RefundLineItem.subtotalSet`: "The subtotal price of a refunded line item in shop and presentment
currencies." (https://shopify.dev/docs/api/admin-graphql/2026-10/objects/RefundLineItem)

**So:** net sales subtracts each line's refunded subtotal (`Lineitem refunded`), never the order's
whole refund. Known deviation: Shopify dates a reversal on its refund day; an order-line copy (and
Shopify's own export) holds it on the order's day.

## Cancelled and test orders (decisions D2, D2b)
- Sales reversals include "order cancellations" (sales report). Gross sales and the order count keep
  cancelled orders ("Pending, canceled, and unpaid orders are included in the reports").
- Cancelling can leave the payment: "Refund later: A refund isn't issued to your customer when you
  cancel the order." (https://help.shopify.com/en/manual/fulfillment/managing-orders/canceling-orders)
- "Test orders aren't included in Sales reports but they're included in your orders export."
  (https://help.shopify.com/en/manual/reports-and-analytics/discrepancies/sales-discrepancies)

**So:** a cancelled order (`Cancelled at` set) and a test order (`Test` true) are left out of net
sales, as Shopify's net sales leaves them. The retail pack leaves cancelled orders out of gross sales
and the order count too (its rule for every source), said by its caveat.

## The 60-day window (decision D4)
- `read_orders`: "Both cover orders created within the last 60 days"; `read_all_orders` "Doesn't grant
  access on its own" (https://shopify.dev/docs/api/usage/access-scopes).
- `Shop.createdAt`: "The date and time when the shop was created."
  (https://shopify.dev/docs/api/admin-graphql/2026-10/objects/Shop)

**So:** a shop created more than 60 days ago is cut at the 60-day day (in the shop's zone), said as
Shopify's limit, never the import's row limit. A younger shop is whole.

## API version and failures
- "Each stable version is supported for a minimum of 12 months"; 2026-01 is accessible until
  2027-01-16; a request naming a version no longer accessible "falls forward" to the oldest one that
  is (https://shopify.dev/docs/api/usage/versioning). Pinned 2026-10.
- The move to 2026-10 changed one value we read, caught by the export oracle on the re-recorded
  pages: "OrderDisplayFulfillmentStatus now returns FULFILLMENT_NOT_REQUIRED for orders with no items
  to fulfill … an order that was fully cancelled or fully refunded before any items were fulfilled.
  Previously, these orders returned `UNFULFILLED`." (Breaking, action required; 2026-07-03;
  https://shopify.dev/changelog/orderdisplayfulfillmentstatus-now-returns-fulfillmentnotrequired).
  The export still writes `unfulfilled`, so the import does too. The 2026-04/07/10 release notes list
  no other change to a field we read (`created_at:>=` unchanged; only `>` now drops the whole second).
- 5xx: "Most are transient, so retry the request"; GraphQL returns `INTERNAL_SERVER_ERROR` in the
  body "instead of 500 Internal Server Error in most circumstances"
  (https://shopify.dev/docs/api/usage/response-codes, https://shopify.dev/docs/api/admin-graphql).
- Stripe: "API v1 `GET` and `DELETE` requests are idempotent"; `Stripe-Should-Retry: false`: "Don't
  retry" (https://docs.stripe.com/error-low-level).
- Throttle: THROTTLED inside a `200 OK`; "The recommended backoff time is one second"; "A single query
  may not exceed a cost of 1,000 points" (https://shopify.dev/docs/api/usage/limits,
  https://shopify.dev/docs/apps/build/apis/graphql-admin/rate-limits).

## Checked on the development store (Shopify's own Orders export, 2026-12-02)
- #1009, paid in EUR (presentment 27.50): the export writes Currency **USD**, Total **30.00**:
  the shop's currency, as D1 reads it.
- #1010, one of two bottles returned with its shipping and **no money back** (`refundCreate` with
  `transactions: []`): `totalRefundedSet` 0.00; the export says "paid", Refunded Amount 0.00. Only
  the refund's lines say a bottle came back (the import's `Lineitem refunded` 10.00).
- #1012, archived (`orderClose`): in the export, and returned by `orders` with no filter.
- #1011, cancelled with restock and no payment recorded: "paid", Cancelled at set.

Unverified (no page says it; checked on the dev store where noted above): that a cancel
without a refund books a money reversal; that cancelled lines read `currentQuantity` 0; that closed
(archived) orders come back from `orders` by default.
