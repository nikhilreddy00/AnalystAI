"""Seed a Shopify DEVELOPMENT store with the orders the import must read (5.8c recording session):
several lines an order, paid and pending, one cancelled, one test order, one with a discount;
6b: one paid in EUR (presentment money), one partly refunded with its tax and shipping, one
cancelled and refunded, one archived. Custom line items (a title, a price, a SKU), so no product
setup is needed. `processedAt` is backdated, but `createdAt` (what the import reads and orders
by) is the day the seed ran: every order is inside read_orders' 60 days.

    uv run python scripts/seed_shopify_test.py   # SHOPIFY_SHOP / _CLIENT_ID / _CLIENT_SECRET in .env

Refuses a store that isn't a development store. Idempotent: a store with orders is left alone.
Not product code: a recording aid."""
from __future__ import annotations

import datetime as dt
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from connectors.imports import SHOPIFY_API as API  # noqa: E402  (the import's own pin)


def _env(name: str) -> str:
    lines = (ROOT / ".env").read_text().splitlines()
    return next((ln.split("=", 1)[1].strip().strip('"') for ln in lines
                 if ln.startswith(f"{name}=")), "")


def main() -> None:
    shop = _env("SHOPIFY_SHOP")
    r = httpx.post(f"https://{shop}/admin/oauth/access_token", timeout=30,
                   data={"grant_type": "client_credentials", "client_id": _env("SHOPIFY_CLIENT_ID"),
                         "client_secret": _env("SHOPIFY_CLIENT_SECRET")})
    if r.status_code != 200:
        sys.exit(f"token: HTTP {r.status_code}")
    headers = {"X-Shopify-Access-Token": r.json()["access_token"]}

    def gql(query: str, **variables) -> dict:
        got = httpx.post(f"https://{shop}/admin/api/{API}/graphql.json", headers=headers,
                         json={"query": query, "variables": variables}, timeout=60).json()
        if got.get("errors"):
            sys.exit(f"graphql: {got['errors']}")
        return got["data"]

    info = gql("""{ shop { plan { partnerDevelopment } }
                    orders(first: 100) { edges { node { id tags cancelledAt closed refunds { id }
                      lineItems(first: 5) { edges { node { id } } } } } } }""")
    if not info["shop"]["plan"]["partnerDevelopment"]:
        sys.exit("refused: not a development store")
    # resumable: each seed order carries its number (a first run tagged its one order bare)
    done = {int(t.rsplit("-", 1)[1]) if t != "seed-5.8c" else 1
            for e in info["orders"]["edges"] for t in e["node"]["tags"] if t.startswith("seed-5.8c")}
    now = dt.datetime.now(dt.timezone.utc)
    create = """mutation($order: OrderCreateOrderInput!, $options: OrderCreateOptionsInput) {
      orderCreate(order: $order, options: $options) {
        order { id name } userErrors { field message } } }"""

    def line(title: str, price: str, qty: int, sku: str, eur: str | None = None,
             tax: str | None = None) -> dict:
        money = {"shopMoney": {"amount": price, "currencyCode": "USD"}}
        if eur:   # what the customer was charged in their currency
            money["presentmentMoney"] = {"amount": eur, "currencyCode": "EUR"}
        out = {"title": title, "quantity": qty, "sku": sku, "priceSet": money}
        if tax:
            out["taxLines"] = [{"title": "State tax", "rate": 0.08, "priceSet": {
                "shopMoney": {"amount": tax, "currencyCode": "USD"}}}]
        return out

    def order(n: int, days_ago: int, lines: list, *, status="PAID", test=False,
              discount: str | None = None, eur: bool = False,
              shipping: str | None = None) -> str | None:
        if n in done:
            return None
        o = {"email": f"buyer{n}@mail.invalid", "currency": "USD", "lineItems": lines,
             "financialStatus": status, "test": test,
             "processedAt": (now - dt.timedelta(days=days_ago)).isoformat(),
             "tags": [f"seed-5.8c-{n}"]}
        if status == "PAID":   # a payment to refund against (a status alone records none: 6b S16)
            total = sum(float(ln["priceSet"]["shopMoney"]["amount"]) * ln["quantity"] for ln in lines)
            o["transactions"] = [{"kind": "SALE", "status": "SUCCESS", "gateway": "manual",
                                  "amountSet": {"shopMoney": {"amount": f"{total:.2f}",
                                                              "currencyCode": "USD"}}}]
        if eur:
            o["presentmentCurrency"] = "EUR"
        if shipping:
            o["shippingLines"] = [{"title": "Standard", "priceSet": {
                "shopMoney": {"amount": shipping, "currencyCode": "USD"}}}]
        if discount:
            o["discountCode"] = {"itemFixedDiscountCode": {
                "code": "SAVE5", "amountSet": {"shopMoney": {"amount": discount,
                                                             "currencyCode": "USD"}}}}
        for _ in range(5):   # a dev store throttles order creation ("Too many attempts")
            got = gql(create, order=o, options={"sendReceipt": False})["orderCreate"]
            if not any("Too many attempts" in e["message"] for e in got["userErrors"]):
                break
            print("throttled: waiting 60 s", flush=True)
            time.sleep(60)
        if got["userErrors"]:
            sys.exit(f"orderCreate: {got['userErrors']}")
        time.sleep(10)
        return got["order"]["id"]

    order(1, 50, [line("Classic Tee", "20.00", 2, "TEE-001"), line("Mug", "12.50", 1, "MUG-001")])
    order(2, 40, [line("Hoodie", "55.00", 1, "HOO-001")])
    order(3, 30, [line("Classic Tee", "20.00", 1, "TEE-001"), line("Cap", "18.00", 3, "CAP-001"),
                  line("Sticker", "3.00", 5, "STK-001")], discount="5.00")
    order(4, 21, [line("Mug", "12.50", 4, "MUG-001")], status="PENDING")
    cancelled = order(5, 14, [line("Hoodie", "55.00", 2, "HOO-001")])
    order(6, 7, [line("Classic Tee", "20.00", 1, "TEE-001")], test=True)
    order(7, 3, [line("Cap", "18.00", 1, "CAP-001"), line("Mug", "12.50", 2, "MUG-001")])
    order(8, 1, [line("Sticker", "3.00", 10, "STK-001")])
    if cancelled is None:   # created by an earlier run: cancelled only if it isn't yet
        cancelled = next((e["node"]["id"] for e in info["orders"]["edges"]
                          if "seed-5.8c-5" in e["node"]["tags"] and not e["node"]["cancelledAt"]),
                         None)
    if cancelled:
        got = gql("""mutation($id: ID!) { orderCancel(orderId: $id, reason: CUSTOMER, refund: false,
                     restock: false, notifyCustomer: false) {
                     orderCancelUserErrors { message } } }""", id=cancelled)
        if errs := got["orderCancel"]["orderCancelUserErrors"]:
            sys.exit(f"orderCancel: {errs}")
    # 6b: new SKUs only, each under 15 units (e2e-106: STK-001's 15 stays the most)
    order(9, 6, [line("Scarf", "30.00", 1, "SCF-001", eur="27.50")], eur=True)
    order(10, 5, [line("Bottle", "10.00", 2, "BTL-001", tax="1.60")], shipping="5.00")
    order(11, 4, [line("Gloves", "25.00", 1, "GLV-001")])
    order(12, 2, [line("Socks", "8.00", 3, "SOK-001")])
    # each step after a creation by the store's state, so a run that stopped is finished by the
    # next (6b S17: a failed step left orders half-seeded)
    state = gql("""{ orders(first: 100, query: "tag:seed-5.8c-10 OR tag:seed-5.8c-11 OR tag:seed-5.8c-12")
                     { edges { node { id tags cancelledAt closed refunds { id }
                       lineItems(first: 5) { edges { node { id } } } } } } }""")
    seeded = {int(t.rsplit("-", 1)[1]): e["node"] for e in state["orders"]["edges"]
              for t in e["node"]["tags"] if t.startswith("seed-5.8c-")}
    if missing := sorted({10, 11, 12} - set(seeded)):   # search lags creation: never skip a step
        sys.exit(f"orders {missing} not searchable yet: run the seed again in a minute (6b R10)")
    if (o := seeded.get(10)) and not o["refunds"]:
        # one bottle back with the shipping, no money paid back: Shopify still reverses the goods
        got = gql(f"""mutation($input: RefundInput!) {{ refundCreate(input: $input)
                      @idempotent(key: "{uuid.uuid4()}") {{
                      refund {{ id totalRefundedSet {{ shopMoney {{ amount }} }} }}
                      userErrors {{ field message }} }} }}""", input={
            "orderId": o["id"], "shipping": {"fullRefund": True}, "transactions": [],
            "refundLineItems": [{"lineItemId": o["lineItems"]["edges"][0]["node"]["id"],
                                 "quantity": 1, "restockType": "NO_RESTOCK"}]})["refundCreate"]
        if got["userErrors"]:
            sys.exit(f"refundCreate: {got['userErrors']}")
        print(f"#10 refund: {got['refund']['totalRefundedSet']['shopMoney']['amount']} money back")
    if (o := seeded.get(11)) and not o["cancelledAt"]:   # no payment recorded: nothing to refund
        got = gql("""mutation($id: ID!) { orderCancel(orderId: $id, reason: CUSTOMER, restock: true,
                     notifyCustomer: false) { orderCancelUserErrors { message } } }""", id=o["id"])
        if errs := got["orderCancel"]["orderCancelUserErrors"]:
            sys.exit(f"orderCancel: {errs}")
    if (o := seeded.get(12)) and not o["closed"]:
        got = gql("""mutation($id: ID!) { orderClose(input: {id: $id}) {
                     userErrors { message } } }""", id=o["id"])
        if errs := got["orderClose"]["userErrors"]:
            sys.exit(f"orderClose: {errs}")
    print("seeded: 12 orders, 16 lines (2 cancelled, 1 test, 1 pending, 1 discounted, 1 in EUR, "
          f"1 returned without money, 1 archived){f'; {len(done)} already there' if done else ''}")


if __name__ == "__main__":
    main()
