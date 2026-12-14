"""Shopify's fetchers by what they send and keep (5.8c mutation gate: the recorded store held 8
orders of at most 3 lines, so no order page past the first, no line page, no window, no cut and no
GraphQL error was ever read). A store answering GraphQL as Shopify does, on the fake socket under
the host-locked client."""
from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest

import connectors.base as base
from connectors import imports as imp
from connectors.imports import ImportFailure
from tests.fake_network import serve

from tests import test_imports as _ti   # noqa: E402
client, _key = _ti.client, _ti._key   # the import tests' fixtures (a route-level test)

HOST = "mystore.myshopify.com"
SECRETS = {"shop": HOST, "client_id": "cid-0000", "key": "shpss_secret000000"}
TOKEN = "shpat_minted0000000000"


def _line(o: int, n: int) -> dict:
    money = {"shopMoney": {"amount": "10.00"}}
    return {"id": f"gid://shopify/LineItem/{o}{n:03d}", "name": f"Item {n}", "sku": f"S{n}",
            "quantity": 1, "vendor": "Acme", "requiresShipping": True, "taxable": True,
            "unfulfilledQuantity": 0, "originalUnitPriceSet": money, "totalDiscountSet": money}


def _order(o: int, lines: int = 1, created: str = "2026-11-20T10:00:00Z") -> dict:
    money = {"shopMoney": {"amount": "10.00"}}
    return {"id": f"gid://shopify/Order/{o}", "name": f"#{o}", "createdAt": created,
            "cancelledAt": None, "test": False, "currencyCode": "USD",
            "presentmentCurrencyCode": "USD",
            "displayFinancialStatus": "PAID", "displayFulfillmentStatus": "FULFILLED",
            **{k: money for k in ("subtotalPriceSet", "totalShippingPriceSet", "totalTaxSet",
                                  "totalPriceSet", "totalDiscountsSet", "totalRefundedSet",
                                  "totalOutstandingSet")},
            "discountCodes": [], "tags": [], "sourceName": "web", "retailLocation": None,
            "_lines": [_line(o, n) for n in range(lines)]}


def _page(items: list, after: str | None, size: int, wrap) -> dict:
    start = int(after) if after else 0
    chunk = items[start:start + size]
    more = start + size < len(items)
    return {"pageInfo": {"hasNextPage": more, "endCursor": str(start + len(chunk)) if more else None},
            "edges": [{"node": wrap(x)} for x in chunk]}


class Shop:
    """A store: the token mint, the shop's zone, its orders newest first paged on endCursor, an
    order's lines past the first page paged on their own. `deny`: a query that answers
    ACCESS_DENIED; `errors`: GraphQL errors for every query."""

    def __init__(self, orders=(), *, tz="Asia/Kolkata", deny=None, errors=None, dev=True,
                 created=None, fail_first=0, scope: str | None = "read_orders"):
        self.orders, self.tz, self.deny, self.errors, self.dev = list(orders), tz, deny, errors, dev
        self.scope = scope   # what the minted token holds (the mint's own answer)
        self.fail_first = fail_first   # GraphQL asks answered INTERNAL_SERVER_ERROR, in a 200
        self.created = created or imp._now().isoformat()   # a shop made today: never cut
        self.asked, self.minted = [], []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/admin/oauth/access_token":
            self.minted.append((request.method, {k: v[0] for k, v in
                                                 parse_qs(request.content.decode()).items()}))
            return httpx.Response(200, json={"access_token": TOKEN, "scope": self.scope})
        assert request.url.path == f"/admin/api/{imp.SHOPIFY_API}/graphql.json"
        assert request.headers["x-shopify-access-token"] == TOKEN and "_shop" not in request.headers
        sent = json.loads(request.content)
        q, v = sent["query"], sent["variables"]
        kind = ("zone" if "ianaTimezone" in q else "test" if "partnerDevelopment" in q
                else "refund_lines" if "refund(id:" in q
                else "lines" if "order(id:" in q else "orders")
        self.asked.append((kind, v))
        # a loop re-asking one page (a cursor never moved on) fails here, never hangs the test
        assert len(self.asked) < 500, f"asked {kind} 500 times"
        if len(self.asked) <= self.fail_first:
            return httpx.Response(200, json={"errors": [{"message": "Internal error",
                                                         "extensions": {"code": "INTERNAL_SERVER_ERROR"}}]})
        if self.errors:
            return httpx.Response(200, json={"errors": self.errors})
        if kind == self.deny:
            return httpx.Response(200, json={"errors": [{"extensions": {"code": "ACCESS_DENIED"}}]})
        if kind == "zone":
            return httpx.Response(200, json={"data": {"shop": {"ianaTimezone": self.tz,
                                                               "createdAt": self.created}}})
        if kind == "test":
            return httpx.Response(200, json={"data": {"shop": {"name": "My Store", "plan": {
                "partnerDevelopment": self.dev}}, "orders": {"edges": []}}})
        if kind == "refund_lines":
            r = next(r for o in self.orders for r in o.get("_refunds", []) if r["id"] == v["id"])
            return httpx.Response(200, json={"data": {"refund": {"refundLineItems": _page(
                r["_lines"], v["after"], imp.LINES_PAGE, lambda x: x)}}})
        if kind == "lines":
            o = next(x for x in self.orders if x["id"] == v["id"])
            return httpx.Response(200, json={"data": {"order": {"lineItems": _page(
                o["_lines"], v["after"], imp.LINES_PAGE, lambda x: x)}}})
        return httpx.Response(200, json={"data": {"orders": _page(
            self.orders, v["after"], imp.ORDERS_PAGE,
            lambda o: {**{k: x for k, x in o.items() if k not in ("_lines", "_refunds")},
                       "refunds": [{"id": r["id"]} for r in o.get("_refunds", [])],
                       "lineItems": _page(o["_lines"], None, imp.LINES_PAGE, lambda x: x)})}})


async def _with(monkeypatch, shop, call):
    serve(monkeypatch, shop)
    async with imp.vendor_client(frozenset({HOST})) as c:
        return await call(c)


def _record(r):   # the records as the fetcher builds them, before the table's projection
    return r


def _free(_nbytes):   # and no budget (Table.rows keeps it)
    return None


async def _orders(monkeypatch, shop, window=None):
    async def go(c):
        return await imp.SHOPIFY_ORDERS.fetch(c, await imp._shopify_auth(c, SECRETS), window,
                                              _record, _free)
    return await _with(monkeypatch, shop, go)


async def _rows(monkeypatch, shop, window=None):
    """The table's rows as a refresh takes them (Table.rows: projected, under the budget)."""
    async def go(c):
        return await imp.SHOPIFY_ORDERS.rows(c, await imp._shopify_auth(c, SECRETS), window)
    return await _with(monkeypatch, shop, go)


async def _failure(monkeypatch, shop, call) -> dict:
    with pytest.raises(ImportFailure) as e:
        await _with(monkeypatch, shop, call)
    return e.value.public()


# ── the store's address and the app's key ─────────────────────────────────────────────────────

@pytest.mark.parametrize("pasted", ["MyStore", "https://mystore.myshopify.com/admin?x=1",
                                    "mystore.myshopify.com?x=1", "mystore.myshopify.com/",
                                    "admin.shopify.com/store/mystore/orders"])
def test_a_store_address_reads_as_its_myshopify_host(pasted):
    assert imp.shop_host(pasted) == HOST


def test_a_store_name_of_sixty_characters_reads_and_sixty_one_doesnt():
    assert imp.shop_host("a" * 60) == "a" * 60 + ".myshopify.com"
    with pytest.raises(ImportFailure) as e:
        imp.shop_host("a" * 61)
    assert e.value.public() == {"code": "bad_shop", "what": ""}


@pytest.mark.parametrize("secrets, code", [
    ({"client_id": "c", "key": "k"}, "bad_shop"),                  # no store
    ({"shop": HOST, "client_id": "c"}, "not_a_key"),               # no secret
    ({"shop": HOST, "key": "k"}, "not_a_key"),                     # no client id
])
def test_an_apps_key_missing_a_part_is_refused_by_its_reason(secrets, code):
    with pytest.raises(ImportFailure) as e:
        imp._shopify_check(secrets)
    assert e.value.public() == {"code": code, "what": ""}


# ── the token ─────────────────────────────────────────────────────────────────────────────────

async def test_a_token_is_minted_by_client_credentials_and_registered_a_secret(monkeypatch):
    shop = Shop()
    token = base.credential_scope()
    try:
        headers = await _with(monkeypatch, shop, lambda c: imp._shopify_auth(c, SECRETS))
        assert TOKEN in base._registry().secrets[0]
    finally:
        base._SCOPE.reset(token)
    assert headers == {"X-Shopify-Access-Token": TOKEN, "_shop": HOST,
                       "_scopes": frozenset({"read_orders"})}   # the mint's own scope (6b R6)
    assert shop.minted == [("POST", {"grant_type": "client_credentials", "client_id": "cid-0000",
                                     "client_secret": "shpss_secret000000"})]
    # a mint answering no scope: the token holds none we know of, so Shopify's 60 days
    shop = Shop(scope=None)
    headers = await _with(monkeypatch, shop, lambda c: imp._shopify_auth(c, SECRETS))
    assert headers["_scopes"] == frozenset() and imp._shopify_window(headers) == imp.SHOPIFY_DAYS
    assert imp._shopify_window({}) == imp.SHOPIFY_DAYS


@pytest.mark.parametrize("status, code", [(400, "bad_key"), (401, "bad_key"), (403, "bad_key"),
                                          (500, "vendor_down")])
async def test_a_refused_mint_is_said_as_the_key_and_a_failing_one_as_the_store(monkeypatch,
                                                                              status, code):
    got = await _failure(monkeypatch, lambda r: httpx.Response(status, json={}),
                         lambda c: imp._shopify_auth(c, SECRETS))
    assert got["code"] == code


@pytest.mark.parametrize("answer", [{}, {"access_token": ""}, {"access_token": 5}])
async def test_a_mint_without_a_token_is_said_as_the_key(monkeypatch, answer):
    got = await _failure(monkeypatch, lambda r: httpx.Response(200, json=answer),
                         lambda c: imp._shopify_auth(c, SECRETS))
    assert got == {"code": "bad_key", "what": ""}


# ── GraphQL's answers ─────────────────────────────────────────────────────────────────────────

async def test_a_throttle_is_waited_out_then_read(monkeypatch):
    waits, answers = [], [{"errors": [{"extensions": {"code": "THROTTLED"}}]},
                          {"data": {"shop": {"ianaTimezone": "UTC"}}}]

    async def sleep(s):
        waits.append(s)
    monkeypatch.setattr(imp.asyncio, "sleep", sleep)
    got = await _with(monkeypatch, lambda r: httpx.Response(200, json=answers.pop(0)),
                      lambda c: imp._gql(c, {"_shop": HOST}, "{ q }", "Orders"))
    assert got == {"shop": {"ianaTimezone": "UTC"}} and waits == [imp.THROTTLE_WAIT_S]


@pytest.mark.parametrize("errors, want", [
    ([{"extensions": {"code": "ACCESS_DENIED", "documentation":
                      "https://shopify.dev/docs/apps/launch/protected-customer-data"}}],
     {"code": "protected_data", "what": "Orders"}),
    ([{"extensions": {"code": "ACCESS_DENIED"}}], {"code": "permission", "what": "Orders"}),
    ([{"message": "Internal error"}], {"code": "vendor_down", "what": "GraphQL"}),
])
async def test_a_graphql_error_inside_a_200_is_its_reason(monkeypatch, errors, want):
    got = await _failure(monkeypatch, lambda r: httpx.Response(200, json={"errors": errors}),
                         lambda c: imp._gql(c, {"_shop": HOST}, "{ q }", "Orders"))
    assert got == want


@pytest.mark.parametrize("answer", [{}, {"data": None}, {"data": [1]}])
async def test_an_answer_without_data_is_a_schema_failure(monkeypatch, answer):
    got = await _failure(monkeypatch, lambda r: httpx.Response(200, json=answer),
                         lambda c: imp._gql(c, {"_shop": HOST}, "{ q }", "Orders"))
    assert got == {"code": "schema", "what": "data"}


async def test_a_refused_graphql_request_names_what_it_read(monkeypatch):
    got = await _failure(monkeypatch, lambda r: httpx.Response(403, json={}),
                         lambda c: imp._gql(c, {"_shop": HOST}, "{ q }", "Orders"))
    assert got == {"code": "permission", "what": "Orders"}


@pytest.mark.parametrize("deny", ["zone", "orders", "lines", "refund_lines"])
async def test_every_query_the_orders_table_sends_names_orders_when_denied(monkeypatch, deny):
    order = _order(1, lines=60)
    _refund(order, 1, (0, "1.00"))
    shop = Shop([order], deny=deny)
    with pytest.raises(ImportFailure) as e:
        await _orders(monkeypatch, shop)
    assert e.value.public() == {"code": "permission", "what": "Orders"}


# ── the key's test ────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("dev", [True, False])
async def test_the_key_test_says_the_stores_name_and_a_development_store_as_test_data(monkeypatch,
                                                                                    dev):
    got = await _with(monkeypatch, Shop(dev=dev), lambda c: imp._shopify_test(c, SECRETS))
    assert got == ("My Store", dev)


async def test_the_key_test_names_orders_when_denied(monkeypatch):
    got = await _failure(monkeypatch, Shop(deny="test"), lambda c: imp._shopify_test(c, SECRETS))
    assert got == {"code": "permission", "what": "Orders"}


# ── orders and their lines ────────────────────────────────────────────────────────────────────

async def test_orders_are_paged_on_their_cursor_to_the_last(monkeypatch):
    shop = Shop([_order(o) for o in range(60, 0, -1)])
    rows, cut = await _orders(monkeypatch, shop)
    assert [r["order"]["id"] for r in rows] == [f"gid://shopify/Order/{o}" for o in range(60, 0, -1)]
    assert cut is None
    assert [v["after"] for k, v in shop.asked if k == "orders"] == [None, "25", "50"]
    assert {r["tz"] for r in rows} == {"Asia/Kolkata"}


async def test_an_orders_lines_past_the_first_page_are_paged_on_their_own(monkeypatch):
    shop = Shop([_order(2, lines=1), _order(1, lines=120)])
    rows, _ = await _orders(monkeypatch, shop)
    big = [r for r in rows if r["order"]["id"] == "gid://shopify/Order/1"]
    assert [r["line"]["id"] for r in big] == [f"gid://shopify/LineItem/1{n:03d}" for n in range(120)]
    assert [(r["first"], r["i"]) for r in big[:2]] == [(True, 0), (False, 1)] and big[-1]["i"] == 119
    assert [(v["id"], v["after"]) for k, v in shop.asked if k == "lines"] == \
        [("gid://shopify/Order/1", "50"), ("gid://shopify/Order/1", "100")]


class Stuck(Shop):
    """Shopify saying more to come on every page of `where` ("orders" or "lineItems") under one
    cursor, or none: a vendor bug that, unread, re-asks for one page forever (the lines loop had
    no other bound). The fake refuses past 40 asks, so a loop that misses it fails, not hangs."""

    def __init__(self, orders, where, cursor):
        super().__init__(orders)
        self.where, self.cursor = where, cursor

    def __call__(self, request):
        assert len(self.asked) < 40, "re-asked for a stuck page"
        r = super().__call__(request)
        body = r.json()

        def stick(x):
            if isinstance(x, dict):
                for k, v in x.items():
                    if k == self.where:
                        v["pageInfo"] = {"hasNextPage": True, "endCursor": self.cursor}
                    stick(v)
            elif isinstance(x, list):
                for v in x:
                    stick(v)
        stick(body)
        return httpx.Response(200, json=body)


@pytest.mark.parametrize("where", ["orders", "lineItems", "refundLineItems"])
@pytest.mark.parametrize("cursor, code", [("7", "repeated_page"), (None, "schema")])
async def test_a_cursor_that_never_moves_on_is_refused_in_its_own_words(monkeypatch, where,
                                                                        cursor, code):
    """A repeated cursor is the same page sent twice (PR #40 review: it was said "missing
    pageInfo.endCursor", and nothing was missing); a missing one stays a schema failure. Every
    paging loop: orders, an order's lines, a refund's lines (6b's loop, untested until now)."""
    order = _order(1)
    _refund(order, 1, (0, "1.00"))
    with pytest.raises(ImportFailure) as e:
        await _orders(monkeypatch, Stuck([order], where, cursor))
    assert e.value.public() == {"code": code, "what": "pageInfo.endCursor"}
    if code == "repeated_page":
        assert imp.said("shopify", e.value.public()) == (
            "Shopify sent the same page twice, so this table wasn't updated. Try again later.")


class Again(Shop):
    """Shopify answering the first orders page to every ask, with more to come under one
    cursor: a repeat that lands on the page crossing the row cap."""

    def __call__(self, request):
        if request.url.path == "/admin/oauth/access_token":   # the mint: a form, not GraphQL
            return super().__call__(request)
        sent = json.loads(request.content)
        if "orders(" in sent["query"] and "order(id:" not in sent["query"] \
                and "refund(id:" not in sent["query"] and "partnerDevelopment" not in sent["query"]:
            sent["variables"]["after"] = None
            request = httpx.Request(request.method, request.url, json=sent, headers={
                k: v for k, v in request.headers.items() if k.lower() != "content-length"})
            body = super().__call__(request).json()
            body["data"]["orders"]["pageInfo"] = {"hasNextPage": True, "endCursor": "1"}
            return httpx.Response(200, json=body)
        return super().__call__(request)


class Resend(Shop):
    """Shopify re-serving the first page of `where` (orders, an order's lines, a refund's lines)
    under one cursor: its first answer says more to come, every later one says more again or,
    `last`, that it is the last page. Either way the same rows arrive twice."""

    KIND = {"orders": "orders", "lineItems": "lines", "refundLineItems": "refund_lines"}

    def __init__(self, orders, where, last):
        super().__init__(orders)
        self.where, self.last, self.stamped = where, last, 0

    def __call__(self, request):
        if request.url.path == "/admin/oauth/access_token":   # the mint: a form, not GraphQL
            return super().__call__(request)
        sent = json.loads(request.content)
        q = sent["query"]
        kind = ("zone" if "ianaTimezone" in q else "test" if "partnerDevelopment" in q
                else "refund_lines" if "refund(id:" in q else "lines" if "order(id:" in q
                else "orders")
        if kind == self.KIND[self.where]:   # the first page again, whatever cursor was asked
            sent["variables"]["after"] = None
            request = httpx.Request(request.method, request.url, json=sent, headers={
                k: v for k, v in request.headers.items() if k.lower() != "content-length"})
        body = super().__call__(request).json()

        def stamp(x):
            if isinstance(x, dict):
                for k, v in x.items():
                    if k == self.where and isinstance(v, dict):
                        self.stamped += 1
                        more = self.stamped == 1 or not self.last
                        v["pageInfo"] = {"hasNextPage": more, "endCursor": "X"}
                    stamp(v)
            elif isinstance(x, list):
                for v in x:
                    stamp(v)
        stamp(body)
        return httpx.Response(200, json=body)


@pytest.mark.parametrize("where", ["orders", "lineItems", "refundLineItems"])
@pytest.mark.parametrize("last", [False, True])
async def test_every_paging_loop_refuses_a_page_sent_again_as_it_arrives(monkeypatch, where, last):
    """PR #40 review round 2 (P58-75, third time): "check a page as it arrives" was written into
    2 of 5 loops by hand; the refund-lines and order-lines loops still checked only when more was
    promised, after using the page, so a refund's last page sent again counted its refund twice.
    One arrival rule for every loop; each loop × each shape of a re-sent page is refused."""
    order = _order(1)
    _refund(order, 1, (0, "1.00"))
    with pytest.raises(ImportFailure) as e:
        await _orders(monkeypatch, Resend([order], where, last))
    assert e.value.public() == {"code": "repeated_page", "what": "pageInfo.endCursor"}


async def test_a_page_sent_again_across_the_row_cap_is_refused_never_filed_with_copies(monkeypatch):
    """PR #40 review (silent-failure m2): the cursor was checked after the page's orders were
    added and the cap checked, so a repeat on the page crossing ROW_CAP was filed as "cut" with
    its copies. A page is checked as it arrives."""
    monkeypatch.setattr(imp, "ROW_CAP", 2)
    with pytest.raises(ImportFailure) as e:
        await _orders(monkeypatch, Again([_order(1)]))
    assert e.value.public() == {"code": "repeated_page", "what": "pageInfo.endCursor"}


@pytest.mark.parametrize("window, q", [("2025-11-24", "created_at:>=2025-11-24"), (None, None)])
async def test_a_window_is_asked_of_shopify_as_its_first_day(monkeypatch, window, q):
    shop = Shop([_order(1)])
    await _orders(monkeypatch, shop, window)
    assert [v["q"] for k, v in shop.asked if k == "orders"] == [q]


async def test_orders_at_the_row_cap_are_said_cut_from_the_last_orders_day(monkeypatch):
    monkeypatch.setattr(imp, "ROW_CAP", 4)
    shop = Shop([_order(3, 2, "2026-11-21T00:30:00Z"), _order(2, 2, "2026-11-20T23:30:00Z"),
                 _order(1, 2, "2026-11-19T10:00:00Z")])
    rows, cut = await _orders(monkeypatch, shop)
    # the day the rows say (the shop's zone, Kolkata: 23:30Z is the 21st), never the UTC day (S8)
    assert len(rows) == 4 and cut == imp.Cut("2026-11-21", "row_limit")


async def test_the_cap_inside_an_order_keeps_its_first_lines_and_pages_no_further(monkeypatch):
    """1b-3b-2-3 review: the cap falling inside an order keeps that order's first lines only (its
    day said), and its lines past the rows left are never asked for (held before projection)."""
    monkeypatch.setattr(imp, "ROW_CAP", 3)
    shop = Shop([_order(2, 2, "2026-11-20T23:30:00Z"), _order(1, 2, "2026-11-19T10:00:00Z")])
    rows, cut = await _orders(monkeypatch, shop)
    assert [(r["order"]["id"][-1], r["i"]) for r in rows] == [("2", 0), ("2", 1), ("1", 0)]
    assert cut == imp.Cut("2026-11-19", "row_limit")
    monkeypatch.setattr(imp, "ROW_CAP", 60)
    shop = Shop([_order(1, 120, "2026-11-20T10:00:00Z")])
    rows, _ = await _orders(monkeypatch, shop)
    assert len(rows) == 60
    assert [k for k, _ in shop.asked].count("lines") == 1   # 50 embedded + one page: 100 ≥ 60


@pytest.mark.parametrize("created, tz, now, scope, cut", [
    # Kolkata: 60 days before 1 Dec 17:30 is 2 Oct 17:30; 2 Oct is partly there, 3 Oct whole (R6)
    ("2025-03-01T00:00:00Z", "Asia/Kolkata", "2026-12-01T12:00:00Z", "read_orders",
     imp.Cut("2026-10-03", "vendor_window")),
    # Los Angeles: 1 Dec 03:00Z is 30 Nov 19:00 PST; its edge 1 Oct 20:00 PDT; 2 Oct whole
    ("2025-03-01T00:00:00Z", "America/Los_Angeles", "2026-12-01T03:00:00Z", "read_orders",
     imp.Cut("2026-10-02", "vendor_window")),
    ("2026-11-01T00:00:00Z", "Asia/Kolkata", "2026-12-01T12:00:00Z", "read_orders", None),
    # Kiritimati (UTC+14): the edge 2 Oct 12:00Z is 3 Oct there, never this machine's day
    ("2025-03-01T00:00:00Z", "Pacific/Kiritimati", "2026-12-01T12:00:00Z", "read_orders",
     imp.Cut("2026-10-04", "vendor_window")),
    # a shop made at the very edge holds no order before it: whole
    ("2026-10-02T12:00:00+00:00", "Asia/Kolkata", "2026-12-01T12:00:00+00:00", "read_orders", None),
    # an app granted read_all_orders gets every order: never cut (silent-failure #3)
    ("2025-03-01T00:00:00Z", "Asia/Kolkata", "2026-12-01T12:00:00Z",
     "read_orders,read_all_orders", None),
])
async def test_a_shop_older_than_shopifys_sixty_days_is_cut_by_them(created, tz, now, scope, cut,
                                                                     monkeypatch):
    """6b S4 (P58-51 for orders): an app without read_all_orders gets "orders created within the
    last 60 days" (shopify.dev access scopes). A shop created before them is cut from the first
    whole day inside them, in its own zone, and said as Shopify's limit; a younger shop, or a
    token holding read_all_orders (the token's own `scope`), is whole."""
    import datetime as dt
    monkeypatch.setattr(imp, "_now", lambda: dt.datetime.fromisoformat(now))
    rows, got = await _orders(monkeypatch, Shop([_order(1)], created=created, tz=tz, scope=scope))
    assert len(rows) == 1 and got == cut


# ── the columns ───────────────────────────────────────────────────────────────────────────────

async def test_an_orders_moments_are_in_the_shops_zone_and_its_own_fields_on_its_first_line(
        monkeypatch):
    o = _order(1, lines=2, created="2026-11-20T20:00:00Z")
    o["totalRefundedSet"] = {"shopMoney": {"amount": None}}
    rows, _ = await _rows(monkeypatch, Shop([o]))
    frame = imp.SHOPIFY_ORDERS.frame(rows)
    assert frame["Created at"].astype(str).tolist() == ["2026-11-21 01:30:00+05:30"] * 2
    assert frame["Total"].isna().tolist() == [False, True]
    assert frame["Refunded Amount"].isna().all()   # a money field Shopify sends as null


def _sold(o: int, refunded: str = "0.00") -> dict:
    """An order of two lines (10.00 + 20.00), 5.00 shipping, 2.40 tax: 37.40."""
    order = _order(o, lines=2, created=f"2026-11-{10 + o % 100}T10:00:00Z")
    money = lambda a: {"shopMoney": {"amount": a}}   # noqa: E731
    order.update(subtotalPriceSet=money("30.00"), totalShippingPriceSet=money("5.00"),
                 totalTaxSet=money("2.40"), totalPriceSet=money("37.40"),
                 totalDiscountsSet=money("0.00"), totalRefundedSet=money(refunded),
                 totalOutstandingSet=money("0.00"))
    for n, (line, price) in enumerate(zip(order["_lines"], ("10.00", "20.00"))):
        line.update(originalUnitPriceSet=money(price), totalDiscountSet=money("0.00"), sku=f"S{n}")
    return order


def _refund(order: dict, rid: int, *lines: tuple[int, str]) -> None:
    order.setdefault("_refunds", []).append({"id": f"gid://shopify/Refund/{rid}", "_lines": [
        {"lineItem": {"id": order["_lines"][i]["id"]}, "subtotalSet": {"shopMoney": {"amount": a}}}
        for i, a in lines]})


async def test_a_partial_refund_takes_off_its_lines_never_its_shipping_or_tax(monkeypatch):
    """6b S3 (Shopify's finances report: "Refunded shipping charges and their taxes don't display
    in the Sales reversals column"): a 10.00 line refunded with its 0.80 tax and the 5.00 shipping
    (15.80 refunded) takes 10.00 off net sales, never 15.80. Three orders of 30.00: 80.00."""
    import io

    import domain_pack
    from connectors.csv_connector import CSVConnector, _read_bytes
    from orchestrator.state import ConnectorConfig, ConnectorType
    first = _sold(1, refunded="15.80")
    first["displayFinancialStatus"] = "PARTIALLY_REFUNDED"
    _refund(first, 1, (0, "10.00"))
    rows, _ = await _rows(monkeypatch, Shop([first, _sold(2), _sold(3)]))
    frame = imp.SHOPIFY_ORDERS.frame(rows)
    assert frame["Lineitem refunded"].astype(float).tolist() == [0, 0, 0, 0, 10.0, 0]
    assert frame["Refunded Amount"].astype(float).sum() == 15.80   # the export's column, as is
    buf = io.BytesIO()
    frame.to_parquet(buf, index=False)
    df = _read_bytes(buf.getvalue(), ".parquet")[0]
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    pack = domain_pack.pack_for("retail")
    assert contract.domain == "retail" and contract.roles.get("refunded_line") == "Lineitem refunded"
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    assert domain_pack.measure(df, roles, pack, "net_sales").value == pytest.approx(80.0)


async def test_a_return_with_no_money_refunded_still_takes_its_line_off(monkeypatch):
    """6b S16: Shopify's sales reversals are "the value of goods returned", money or not; a
    refund may record returned lines with no transaction (totalRefundedSet 0). Its lines are
    read all the same: asking for them only when money was refunded left the return in sales."""
    order = _sold(1, refunded="0.00")
    _refund(order, 1, (0, "10.00"), (1, "0.00"))   # a line of 0.00 back takes off 0.00
    rows, _ = await _rows(monkeypatch, Shop([order, _sold(2)]))
    assert imp.SHOPIFY_ORDERS.frame(rows)["Lineitem refunded"].astype(float).tolist() == \
        [0, 0, 10.0, 0]


async def test_a_refunds_lines_are_paged_and_a_refund_of_shipping_only_takes_off_nothing(monkeypatch):
    """Every page of a refund's lines (never the first only), two refunds on one line summed, and
    an order refunded only its shipping: no line refunded."""
    big = _order(1, lines=60, created="2026-11-20T10:00:00Z")
    big["totalRefundedSet"] = {"shopMoney": {"amount": "65.00"}}
    _refund(big, 1, *((i, "1.00") for i in range(60)))
    _refund(big, 2, (0, "5.00"))
    shipping = _order(2, lines=1, created="2026-11-19T10:00:00Z")
    shipping["totalRefundedSet"] = {"shopMoney": {"amount": "5.00"}}
    _refund(shipping, 3)
    shop = Shop([big, shipping])
    rows, _ = await _rows(monkeypatch, shop)
    got = imp.SHOPIFY_ORDERS.frame(rows)["Lineitem refunded"].astype(float).tolist()
    assert got == [6.0] + [1.0] * 59 + [0.0]
    asked = [v.get("after") for k, v in shop.asked if k == "refund_lines"]
    assert asked == [None, str(imp.LINES_PAGE), None, None]   # refund 1 in two pages, 2, 3
    plain = Shop([_sold(4)])   # nothing refunded: no refund is asked for
    await _orders(monkeypatch, plain)
    assert [k for k, _ in plain.asked] == ["zone", "orders"]


async def test_orders_billed_in_another_currency_are_said_as_converted_by_shopify(monkeypatch):
    """6b D1: money is the shop's currency, as every Shopify report and the export (shopMoney,
    converted by Shopify when it charged the order); the table says how many orders a customer
    paid in another currency, never silently."""
    eur, usd, cad = _sold(1), _sold(2), _sold(3)
    eur["presentmentCurrencyCode"], cad["presentmentCurrencyCode"] = "EUR", "CAD"
    rows, _ = await _rows(monkeypatch, Shop([eur, usd, cad]))
    assert imp.SHOPIFY_ORDERS.notes(rows) == (
        "2 orders were paid in another currency (CAD, EUR); Shopify converted them to the "
        "shop's currency (USD) when it charged them, as its own reports do.")
    rows, _ = await _rows(monkeypatch, Shop([eur, usd]))   # one: 'it', never 'them'
    assert imp.SHOPIFY_ORDERS.notes(rows) == (
        "1 order was paid in another currency (EUR); Shopify converted it to the shop's currency "
        "(USD) when it charged it, as its own reports do.")
    moved = _sold(4)   # a shop that changed its currency: both shop currencies named
    moved["currencyCode"], moved["presentmentCurrencyCode"] = "CAD", "EUR"
    rows, _ = await _rows(monkeypatch, Shop([eur, moved]))
    assert "converted them to the shop's currency (CAD, USD) when" in imp.SHOPIFY_ORDERS.notes(rows)
    rows, _ = await _rows(monkeypatch, Shop([usd]))
    assert imp.SHOPIFY_ORDERS.notes(rows) is None


@pytest.mark.parametrize("first, unnamed", [(1001, False), (1, True)])
async def test_a_shop_that_changed_its_currency_sums_money_in_one_and_counts_every_order(
        first, unnamed, monkeypatch):
    """P58-47/60 on Shopify's layout (the currency on an order's first line only): a shop that
    moved from USD to CAD. Net sales in USD only, said; the order count keeps both. #1001: the
    order's currency is carried down its lines. #1 (a name the pack reads as no order key, like
    a store's own name format): S14, a line with no currency beside two is no USD money."""
    import io

    import domain_pack
    from agents.visualization_agent import pack_kpis
    from connectors.csv_connector import CSVConnector, _read_bytes
    from orchestrator.state import ConnectorConfig, ConnectorType
    from tests.test_oracle import _prepared
    orders = [_sold(o) for o in range(first, first + 5)]
    for o in orders[3:]:
        o["currencyCode"] = o["presentmentCurrencyCode"] = "CAD"
    rows, _ = await _rows(monkeypatch, Shop(orders))
    buf = io.BytesIO()
    imp.SHOPIFY_ORDERS.frame(rows).to_parquet(buf, index=False)
    df = _read_bytes(buf.getvalue(), ".parquet")[0]
    contract = CSVConnector(ConnectorConfig(type=ConnectorType.CSV)).build_data_contract(df)
    _, clean, contract, _ = _prepared(df, contract, ConnectorType.CSV, {})
    pack = domain_pack.pack_for("retail")
    roles = {r: c for r, c in contract.roles.items() if c in clean.columns}
    # no order key: even a USD order's second line states no currency, so only the 3 lines that
    # say USD are USD money (fail-closed, said "or none"); never CAD's 40.00 read as USD
    usd = 30.0 if unnamed else 90.0
    assert domain_pack.measure(clean, roles, pack, "net_sales").value == pytest.approx(usd)
    if unnamed:   # a weak match (no order key): no tiles; the money's words still say it
        _, said = domain_pack.rows_for(clean, contract, "Lineitem price")
        assert said.startswith("USD only:") and "or none" in said, said
        return
    # orders are counted by their key, every currency (P58-60)
    assert domain_pack.measure(clean, roles, pack, "orders").value == 5
    tiles = {k.recipe.kpi: k for k in pack_kpis(clean, contract)}
    assert tiles["net_sales"].value.endswith("90.00") and tiles["orders"].value == "5", tiles
    said = tiles["net_sales"].context
    assert said.startswith("USD only:") and "or none" not in said, said


@pytest.mark.parametrize("api, export", [("FULFILLMENT_NOT_REQUIRED", "unfulfilled"),
                                         ("UNFULFILLED", "unfulfilled"), ("FULFILLED", "fulfilled"),
                                         ("PARTIALLY_FULFILLED", "partially_fulfilled"), (None, None)])
def test_an_orders_fulfillment_status_reads_as_the_export_writes_it(api, export):
    """2026-10 says FULFILLMENT_NOT_REQUIRED for an order with nothing left to fulfil (a cancelled
    one); "Previously, these orders returned UNFULFILLED", and the export still writes
    `unfulfilled` (shopify.dev changelog, 2026-07-03; the recorded export's #1005)."""
    o = _order(1)
    o["displayFulfillmentStatus"] = api
    status = next(c for c in imp.SHOPIFY_ORDERS.columns if c.name == "Fulfillment Status")
    assert status.get({"order": o, "line": o["_lines"][0], "first": True, "i": 0}) == export


async def test_a_graphql_internal_error_is_asked_once_more_then_said_as_shopify(monkeypatch):
    """6b S7: GraphQL returns INTERNAL_SERVER_ERROR in the body "instead of 500 Internal Server
    Error in most circumstances" (shopify.dev admin-graphql): one more ask, as fetch's 5xx."""
    shop = Shop([_order(1)], fail_first=1)
    rows, _ = await _orders(monkeypatch, shop)
    assert len(rows) == 1 and [k for k, _ in shop.asked][:3] == ["zone", "zone", "orders"]
    got = await _failure(monkeypatch, Shop([_order(1)], fail_first=2),
                         lambda c: imp.SHOPIFY_ORDERS.fetch(c, {"X-Shopify-Access-Token": TOKEN,
                                                                "_shop": HOST}, None, _record,
                                                               _free))
    assert got == {"code": "vendor_down", "what": "GraphQL"}


def test_every_recorded_query_asks_well_under_shopifys_cost_limit():
    """6b R11 (senior m5): "A single query may not exceed a cost of 1,000 points"; the orders
    page asks 25 orders × 50 lines. Shopify's own count, from the recording, stays under it."""
    import pathlib
    pages = json.loads((pathlib.Path(__file__).parent / "fixtures" / "imports" / "shopify"
                        / "pages.json").read_text())["pages"]
    costs = [p["body"]["extensions"]["cost"]["requestedQueryCost"] for p in pages
             if "extensions" in p.get("body", {})]
    assert costs and max(costs) < 1000, costs


async def test_a_vendor_window_cut_reaches_the_card_through_a_refresh(client, monkeypatch):
    """6b R11: refresh stores cut_by beside cut_from; dropped, a Shopify window cut would read as
    our row limit. The recorded store (created 2026-11-23) refreshed in March 2027."""
    import datetime as dt

    from tests.test_imports import SHOP, _settle, recorded
    monkeypatch.setattr(imp, "_now", lambda: dt.datetime(2027, 3, 1, 12, tzinfo=dt.timezone.utc))
    serve(monkeypatch, recorded("shopify"))
    body = (await client.post("/api/imports", json=SHOP)).json()
    await _settle(client)
    view = (await client.get(f"/api/imports/{body['id']}")).json()
    orders = next(t for t in view["tables"] if t["name"] == "orders")
    # New York: 1 Mar 12:00Z is 07:00 EST; the edge 31 Dec 07:00; the first whole day 1 Jan
    assert orders["cut_by"] == "vendor_window" and orders["cut_from"] == "2027-01-01", orders


@pytest.mark.parametrize("scope, days", [("read_orders", 60), ("read_orders,read_all_orders", None)])
async def test_the_60_day_window_is_the_tokens_own_on_every_reader(scope, days, client, monkeypatch):
    """6b C3 (R6's other readers): a token holding read_all_orders has no 60-day window, so its
    import offers the 12-month choice and the deadline advice; one without it doesn't."""
    serve(monkeypatch, Shop([_order(1)], scope=scope))
    body = (await client.post("/api/imports", json={"vendor": "shopify", **SECRETS})).json()
    from tests.test_imports import _settle
    await _settle(client)
    view = (await client.get(f"/api/imports/{body['id']}")).json()
    assert view["window_days"] == days, view
    r = await client.put(f"/api/imports/{body['id']}/window", json={"last_12_months": True})
    assert r.status_code == (409 if days else 200), r.text


def test_shopifys_pinned_api_version_has_ninety_days_left():
    """Shopify serves a stable version for 12 months, then silently "falls forward" to the oldest one
    still served (shopify.dev/docs/api/usage/versioning): field shapes would change unseen. The pin
    moves on with 90 days left to re-record (6b S5: 2026-01 ended 2027-01-16)."""
    import datetime as dt
    year, month = map(int, imp.SHOPIFY_API.split("-"))
    left = (dt.date(year + 1, month, 1) - dt.date.today()).days
    assert left >= 90, f"move SHOPIFY_API on from {imp.SHOPIFY_API}: {left} days left"
