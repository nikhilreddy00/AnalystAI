"""The 5.8c audit's findings on imports, each through the route (audit pass 1: a senior audit and
five reviewers). The fixtures are tests/test_imports.py's: the route, the store, the one reader,
a Stripe answering on the fake socket."""
from __future__ import annotations

import httpx
import pytest

from tests import test_imports as _ti
from tests.fake_network import serve
from tests.test_imports import _connect, _good_then, _inv, _settle, _sub, _tables, Stripe

client, _key = _ti.client, _ti._key   # the import tests' fixtures


def _no_gap(monkeypatch):
    import memory.session_store as ss
    monkeypatch.setattr(ss, "REFRESH_GAP_S", 0)


async def _latest(client, dataset_ids) -> dict:
    return {d: (await client.get(f"/api/datasets/{d}")).json()["latest"]["id"]
            for d in dataset_ids}


async def test_a_deleted_import_files_nothing_more_and_reads_no_more(client, monkeypatch):
    """Four reviewers: the running refresh kept the deleted import's key and filed new versions
    into the tables the user kept."""
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    body = (await _connect(client)).json()
    ids = [t["dataset_id"] for t in body["tables"]]
    before = await _latest(client, ids)
    _no_gap(monkeypatch)
    later = Stripe([_sub(1), _sub(2)], [_inv(1), _inv(2)])   # new data: a refresh would file it
    serve(monkeypatch, later)
    assert (await client.post(f"/api/imports/{body['id']}/refresh")).status_code == 202
    assert (await client.delete(f"/api/imports/{body['id']}?tables=false")).status_code == 200
    await _settle(client)
    assert await _latest(client, ids) == before
    assert "/v1/invoices" not in {p for p, _ in later.seen}   # no table begun after the delete


async def test_a_new_key_while_a_refresh_runs_is_refused(client, monkeypatch):
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    body = (await _connect(client)).json()
    _no_gap(monkeypatch)
    await client.post(f"/api/imports/{body['id']}/refresh")
    r = await client.put(f"/api/imports/{body['id']}/key",
                         json={"vendor": "stripe", "key": "rk_test_" "51CANARYimportKEY0000000000"})
    assert r.status_code == 409 and "refresh is running" in r.json()["detail"]
    await _settle(client)


async def test_a_new_key_clears_the_old_keys_failure_and_its_lockout(client, monkeypatch):
    """Senior audit m1: after a revoked key's three tries, the replaced key was refused for an
    hour and the card still said the key was rejected."""
    after, _ = await _good_then(client, monkeypatch, Stripe([_sub(1)], [_inv(1)], key="other"))
    for _ in range(2):
        await client.post(f"/api/imports/{after['id']}/refresh")
        await _settle(client)
    r = await client.put(f"/api/imports/{after['id']}/key",
                         json={"vendor": "stripe", "key": "rk_test_" "51CANARYimportKEY0000000000"})
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    assert r.status_code == 400   # the fake still wants "other": the new key is tested first
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)], key="rk_test_" "51NEWKEY0000000000000000"))
    r = await client.put(f"/api/imports/{after['id']}/key",
                         json={"vendor": "stripe", "key": "rk_test_" "51NEWKEY0000000000000000"})
    assert r.status_code == 200 and r.json()["state"] == "idle"
    assert not any(t["said"] for t in r.json()["tables"])
    # a new key mends the key, not the data: the copy is still older than the failed refresh
    # (6a review M1: the cleared error had erased "stale" from every answer)
    did = after["tables"][0]["dataset_id"]
    assert (await client.get(f"/api/datasets/{did}")).json()["import"]["stale"]
    assert (await client.post(f"/api/imports/{after['id']}/refresh")).status_code == 202
    await _settle(client)
    assert not (await client.get(f"/api/datasets/{did}")).json()["import"]["stale"]


@pytest.mark.parametrize("how", ["delete", "split"])
async def test_an_imports_table_is_changed_through_its_import_only(client, monkeypatch, how):
    """Senior audit M1 / code review 2: a table deleted or a version split off in the Datasets
    view left the import failing 'unexpected' on every refresh after."""
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    body = (await _connect(client)).json()
    did = body["tables"][0]["dataset_id"]
    if how == "delete":
        r = await client.delete(f"/api/datasets/{did}")
    else:
        v = (await client.get(f"/api/datasets/{did}")).json()["latest"]["id"]
        r = await client.post(f"/api/datasets/versions/{v}/split")
    assert r.status_code == 409 and "Stripe" in r.json()["detail"]


async def test_one_tables_unexpected_error_leaves_the_next_table_its_refresh(client, monkeypatch):
    """Senior audit m4: an error outside the reason codes in Subscriptions marked Invoices
    'unexpected' too, never fetched."""
    from connectors import imports as imp

    async def broken(*_a, **_k):
        raise KeyError("a field Stripe dropped")
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    body = (await _connect(client)).json()
    ids = {t["name"]: t["dataset_id"] for t in body["tables"]}
    before = await _latest(client, ids.values())
    _no_gap(monkeypatch)
    monkeypatch.setattr(imp.STRIPE_SUBSCRIPTIONS, "fetch", broken)
    serve(monkeypatch, Stripe([_sub(1), _sub(2)], [_inv(1), _inv(2)]))
    await client.post(f"/api/imports/{body['id']}/refresh")
    await _settle(client)
    t = _tables((await client.get(f"/api/imports/{body['id']}")).json())
    assert t["subscriptions"]["error"]["code"] == "unexpected" and t["invoices"]["error"] is None
    now = await _latest(client, ids.values())
    assert now[ids["subscriptions"]] == before[ids["subscriptions"]]
    assert now[ids["invoices"]] != before[ids["invoices"]]


async def test_a_failed_table_says_its_failure_never_its_last_runs_filing(client, monkeypatch):
    """Type review 1: 'no changes since the last copy' stood beside the failure it followed."""
    after, _ = await _good_then(client, monkeypatch, Stripe([_sub(1)], [_inv(1)], key="other"))
    assert all("filed" not in t for t in after["tables"])


async def test_an_answer_that_isnt_an_object_is_said_in_words(client, monkeypatch):
    """Silent-failure hunt 4: a JSON list where an object belongs was a bare 500."""
    def odd(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=["not", "an", "object"])
    serve(monkeypatch, odd)
    r = await _connect(client)
    assert r.status_code == 400 and "Stripe" in r.json()["detail"]


async def test_a_user_has_at_most_five_imports(client, monkeypatch):
    """Security review 1: each import is a refresh of up to the row cap in memory."""
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    for _ in range(5):
        assert (await _connect(client)).status_code == 201
    r = await _connect(client)
    assert r.status_code == 409 and "five" in r.json()["detail"]


class _Held:
    """Refreshes that run until let go, each on its own gate (as a refresh waiting on the one
    reader with its rows in memory), in the order they started: (user, import id, the row's
    window and started_at as the refresh got it)."""

    def __init__(self) -> None:
        self.started: list[tuple] = []
        self._gates: list = []

    async def refresh(self, store, rec, token, file_table) -> None:
        import asyncio
        gate = asyncio.Event()
        self.started.append((rec.user_id, rec.id, rec.window_from, rec.started_at, rec.progress))
        self._gates.append(gate)
        await gate.wait()

    def users(self) -> list[str]:
        return [s[0] for s in self.started]

    def free(self, n: int = 1) -> None:
        """The n oldest still-running refreshes end."""
        for gate in [g for g in self._gates if not g.is_set()][:n]:
            gate.set()

    async def until(self, n: int) -> None:
        """n refreshes have started (bounded: one that never starts fails the test)."""
        import asyncio

        async def wait() -> None:
            while len(self.started) < n:
                await asyncio.sleep(0.005)
        await asyncio.wait_for(wait(), 10)
        await asyncio.sleep(0.05)   # and no other started with it


@pytest.fixture
async def held(client, monkeypatch):
    """P58-55 (1b-3b-1), P58-105 (1b-3b-2-1): `held(cap)` → a `_Held` whose refreshes run until
    freed, the process's cap set to `cap`. Every held refresh is let go and settled at the end, so
    a failing test never hangs. The app makes its slots on its first refresh, with the cap then:
    idle slots made earlier (a `_connect`'s real refresh) are dropped, so the new cap holds
    (review: code-review 5)."""
    import api.routes.imports as routes
    h = _Held()

    def hold(cap: int) -> _Held:
        monkeypatch.setattr(routes, "MAX_REFRESHES", cap, raising=False)
        monkeypatch.setattr(routes.imp, "refresh", h.refresh)
        state = client._transport.app.state.__dict__
        if (s := state.get("refresh_slots")) is not None:
            assert not (s.granted or s.waiting), "held(cap) after a refresh is under way"
            del state["refresh_slots"]
        return h
    yield hold
    import asyncio

    async def drain() -> None:   # each freed refresh lets a waiter start: free those too
        while getattr(client._transport.app.state, "import_tasks", None):
            h.free(len(h._gates))
            await asyncio.sleep(0.01)
    await asyncio.wait_for(drain(), 10)


QUEUED = {"queued": True}


def _slots_of(client):
    return client._transport.app.state.refresh_slots


async def _get(client, import_id: str) -> dict:
    import asyncio
    return (await asyncio.wait_for(client.get(f"/api/imports/{import_id}"), 10)).json()


async def _create(client, uid: str | None = None):
    if uid:   # the same app (its one set of slots), another signed-in user
        from api.auth import get_current_user
        from tests.conftest import signed_in
        client._transport.app.dependency_overrides[get_current_user] = signed_in(uid)
    import asyncio   # bounded: a request left waiting for a slot fails the test, never hangs it
    return await asyncio.wait_for(
        client.post("/api/imports", json={"vendor": "stripe", "key": _ti.KEY}), 10)


async def test_one_user_waits_past_their_share_and_a_full_server_queues(client, monkeypatch,
                                                                          held):
    """P58-55: a process runs at most MAX_REFRESHES, half a user's (1b-3b-1 security review: one
    account could hold all four). P58-105: past either a refresh waits its turn, never a 503: the
    card says it waits, and it runs when a slot frees."""
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    done = (await _connect(client)).json()   # its refresh ran to its end: free to refresh again
    _no_gap(monkeypatch)
    h = held(4)
    made = [(await _create(client, "u1")).json() for _ in range(3)]
    await h.until(2)
    assert h.users() == ["u1", "u1"]                       # the third waits past u1's share
    assert (await _get(client, made[2]["id"]))["progress"] == QUEUED
    await _create(client, "u2")
    await h.until(3)
    assert h.users()[2] == "u2"                            # another user runs at once
    await _create(client, "u3")
    await h.until(4)                                       # the server is full
    from api.auth import get_current_user
    from tests.conftest import signed_in
    client._transport.app.dependency_overrides[get_current_user] = signed_in("u1")
    import asyncio
    r = await asyncio.wait_for(client.post(f"/api/imports/{done['id']}/refresh"), 10)
    assert r.status_code == 202   # queued, never refused (the card's next poll says it waits)
    await asyncio.sleep(0.05)
    assert (await _get(client, done["id"]))["progress"] == QUEUED
    h.free(1)   # one of u1's ends: u1's oldest waiter goes next (no one else waits)
    await h.until(5)
    assert h.started[4][:2] == ("u1", made[2]["id"])
    h.free(1)
    await h.until(6)
    assert h.started[5][:2] == ("u1", done["id"])


async def test_two_accounts_never_keep_a_third_from_importing(client, monkeypatch, held):
    """P58-105 (1b-3b-1 security review; pinned xfail-strict there): with 4 slots and 2 a user,
    two accounts hold them all. A third user's import is made and waits; the first slot that
    frees is its, before either account's waiting ones."""
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    h = held(4)
    for u in ("attacker-1",) * 3 + ("attacker-2",) * 3:
        assert (await _create(client, u)).status_code == 201
    await h.until(4)
    r = await _create(client, "victim")
    assert r.status_code == 201 and (await _get(client, r.json()["id"]))["progress"] == QUEUED
    h.free(1)   # an attacker-1 refresh ends
    await h.until(5)
    assert h.users()[4] == "victim"


async def test_k_accounts_wait_in_turn(client, monkeypatch, held):
    """Plan debate round 2: ties broken by line order let an account that had just run pass a
    user who never had. Three accounts, two imports each, queued before the victim; 2 slots, 1 a
    user: each slot that frees goes to a user not yet served, the victim by the second."""
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    h = held(2)
    for u in ("x", "x", "y", "y", "z", "z", "victim"):
        await _create(client, u)
    await h.until(2)
    assert h.users() == ["x", "y"]
    h.free(1)   # x's ends: z never ran, x did
    await h.until(3)
    assert h.users()[2] == "z"
    h.free(1)   # y's ends: the victim never ran
    await h.until(4)
    assert h.users()[3] == "victim"


async def test_a_waiting_refresh_never_reads_interrupted(client, monkeypatch, held):
    """A claim past deadline + margin reads interrupted: a refresh waiting longer re-stamps it."""
    import asyncio
    import api.routes.imports as routes
    import memory.session_store as ss
    monkeypatch.setattr(ss, "REFRESH_DEADLINE_S", 0.5)   # 10x the beat: a slow runner's pause
    monkeypatch.setattr(ss, "_REFRESH_MARGIN_S", 0.5)    # never reads as a missed beat
    monkeypatch.setattr(routes, "_BEAT_S", 0.05)
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    h = held(1)
    await _create(client, "u1")
    waiting = (await _create(client, "u2")).json()
    await asyncio.sleep(1.5)   # past deadline + margin
    got = await _get(client, waiting["id"])
    assert (got["state"], got["interrupted"], got["progress"]) == ("refreshing", False, QUEUED)
    h.free(1)
    await h.until(2)
    assert h.users() == ["u1", "u2"]


async def test_a_waiting_refreshs_deadline_starts_at_its_turn(client, monkeypatch, held):
    """The 15 minutes (and the card's 'min of 15') count from the slot, not the click."""
    import asyncio
    import datetime as dt
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    h = held(1)
    await _create(client, "u1")
    await _create(client, "u2")
    await asyncio.sleep(0.3)
    turn = dt.datetime.now(dt.timezone.utc)
    h.free(1)
    await h.until(2)
    assert h.started[1][3] >= turn
    # and the card stops saying it waits at its turn, before the refresh's first write (review:
    # code-review 3, silent-failure hunt 4)
    assert h.started[1][4] != QUEUED


async def test_a_waiting_refresh_uses_the_window_set_while_it_waited(client, monkeypatch, held):
    """Plan debate round 1: the waiter ran the row as it was at the click, so a 12-month choice
    made while it waited fetched the old window under the new words."""
    import asyncio
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    h = held(1)
    await _create(client, "u1")
    waiting = (await _create(client, "u2")).json()
    r = await asyncio.wait_for(client.put(f"/api/imports/{waiting['id']}/window",
                                          json={"last_12_months": True}), 10)
    h.free(1)
    await h.until(2)
    assert h.started[1][2] == r.json()["window_from"] is not None


async def test_a_waiting_refresh_cancelled_takes_no_slot_and_writes_nothing(client, monkeypatch,
                                                                             held):
    """A shutdown cancels the task: a waiter releases nothing it never took, and its row is left
    ended as failed at once (review round: code-review 1 and the silent-failure hunt 1 found it
    read "waiting" for 17 minutes, the key locked); its earlier tables stay stale (older than
    the claim's stamp)."""
    import asyncio
    from api.auth import get_current_user
    from tests.conftest import signed_in
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    done = (await _connect(client)).json()   # u1's, run to its end: its tables filed
    _no_gap(monkeypatch)
    h = held(1)
    await _create(client, "u2")   # holds the one slot
    client._transport.app.dependency_overrides[get_current_user] = signed_in("u1")
    assert (await asyncio.wait_for(client.post(f"/api/imports/{done['id']}/refresh"), 10)
            ).status_code == 202
    await asyncio.sleep(0.05)
    assert (await _get(client, done["id"]))["progress"] == QUEUED
    task = next(t for t in client._transport.app.state.import_tasks
                if t.get_name() == f"import-refresh:{done['id']}")
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    slots = _slots_of(client)
    assert (len(slots.granted), slots.waiting) == (1, [])
    got = await _get(client, done["id"])   # the card: "The last refresh didn't finish" (a failed
    assert (got["state"], got["progress"]) == ("failed", None)   # refresh's own words), free again
    did = done["tables"][0]["dataset_id"]
    assert (await asyncio.wait_for(client.get(f"/api/datasets/{did}"), 10)).json()["import"]["stale"]
    h.free(1)
    await _create(client, "u3")
    await h.until(2)
    assert h.users() == ["u2", "u3"]


@pytest.mark.parametrize("how", ["deleted", "beat raises", "lost at its turn"])
async def test_a_waiter_that_loses_its_row_or_store_leaves_the_line(client, monkeypatch, held,
                                                                    caplog, how):
    """Plan debate round 1: whatever ends a waiter (its import deleted, the store failing on a
    beat, the row lost at its turn), it never refreshes and its place or slot comes back."""
    import asyncio
    import logging
    import api.routes.imports as routes
    # lost at its turn: no beat between (review: pr-test-analyzer 2, a beat's False ended it)
    monkeypatch.setattr(routes, "_BEAT_S", 10 if how == "lost at its turn" else 0.02)
    caplog.set_level(logging.INFO, logger=routes.log.name)
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    h = held(1)
    await _create(client, "u1")
    waiting = (await _create(client, "u2")).json()
    store = client._transport.app.state.session_store
    real, turn, at_turn = store.save_refresh, asyncio.Event(), []

    async def save(import_id, token, **kw):
        if import_id == waiting["id"] and set(kw) == {"started_at"}:   # a beat
            if how == "beat raises":
                raise RuntimeError("store down")
        if import_id == waiting["id"] and turn.is_set() and "started_at" in kw:   # its turn's
            at_turn.append(kw)
            if how == "lost at its turn":
                return False
        return await real(import_id, token, **kw)
    monkeypatch.setattr(store, "save_refresh", save)
    if how == "deleted":
        await asyncio.wait_for(client.delete(f"/api/imports/{waiting['id']}"), 10)
    await asyncio.sleep(0.1)
    turn.set()
    h.free(1)
    await asyncio.sleep(0.1)
    await _create(client, "u3")
    await h.until(2)
    assert h.users() == ["u1", "u3"]
    slots = _slots_of(client)
    assert len(slots.granted) == 1 and slots.waiting == []
    if how == "lost at its turn":
        assert len(at_turn) == 1   # the turn's own stamp ended it, once
    if how != "beat raises":   # (a raise is logged by the task's done-callback)
        assert f"queued refresh lost its row: {waiting['id']}" in caplog.text   # (silent hunt 3)


async def test_a_waiting_refresh_is_said_as_running_when_asked_again(client, monkeypatch, held):
    """Review (pr-test-analyzer 6): a second click on a waiting import takes no second claim."""
    import asyncio
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    held(1)
    await _create(client, "u1")
    waiting = (await _create(client, "u2")).json()
    r = await asyncio.wait_for(client.post(f"/api/imports/{waiting['id']}/refresh"), 10)
    assert (r.status_code, r.json()["detail"]) == (409, _ti_busy("running"))


def test_a_user_who_left_the_line_comes_back_as_new():
    """Review (pr-test-analyzer 1, security low): a user's mark goes with its last waiter and
    slot, so one who comes back ranks as never served. Pinned as the stated behaviour: no key is
    kept per user who ever refreshed, and the running count still ranks first."""
    import asyncio
    from api.routes.imports import _Slots

    async def go() -> None:
        s = _Slots(2)
        a, _, c = s.take("a"), s.take("b"), s.take("c")
        b2 = s.take("b")
        s.done("a", a)   # c (never served) before b's second (served)
        assert (c.done(), b2.done()) == (True, False)
        a2 = s.take("a")   # a left the line entirely: back as never served
        s.done("c", c)
        assert (a2.done(), b2.done()) == (True, False)
    asyncio.run(go())


def test_a_slot_given_back_twice_frees_one_and_a_granted_waiter_gone_gives_it_on():
    """1b-3b-1 audit (carried): a double release had no direct test. A waiter granted and then
    cancelled before it ran gives its slot to the next."""
    import asyncio
    from api.routes.imports import _Slots

    async def go() -> None:
        s = _Slots(2)
        a, b, c, d = s.take("a"), s.take("b"), s.take("c"), s.take("d")
        assert (a.done(), b.done(), c.done(), d.done()) == (True, True, False, False)
        s.done("a", a)
        s.done("a", a)   # twice: one slot back, never two
        assert (c.done(), d.done(), len(s.granted)) == (True, False, 2)
        s.done("c", c)   # granted, then gone before it ran (its task's finally): d gets it
        assert d.done() and len(s.granted) == 2 and s.waiting == []
        s.done("b", b)
        s.done("d", d)
        assert (s.granted, s.running, s.turn) == (set(), {}, {})   # nothing kept per user
    asyncio.run(go())


async def test_a_running_refresh_at_the_cap_is_still_said_as_running(client, monkeypatch, held):
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    held(1)
    body = (await _create(client)).json()
    r = await client.post(f"/api/imports/{body['id']}/refresh")
    assert (r.status_code, r.json()["detail"]) == (409, _ti_busy("running"))


def _ti_busy(verdict: str) -> str:
    from api.routes.imports import _BUSY
    return _BUSY[verdict]


async def test_a_refused_key_never_takes_a_refresh_slot(client, monkeypatch, held):
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)], key="another"))
    h = held(1)
    for _ in range(3):
        r = await _create(client)
        assert r.status_code == 400 and "rejected the key" in r.json()["detail"]
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    assert (await _create(client)).status_code == 201
    await h.until(1)   # runs at once: no refused key took the one slot or a place in line


async def test_a_create_that_fails_takes_no_slot(client, monkeypatch, held):
    """1b-3b-1 review: a create that failed after taking its slot kept it. A request now takes
    none (its refresh's task does), so a failed one has nothing to give back."""
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    h = held(1)
    store = client._transport.app.state.session_store
    real = store.create_import

    async def broken(*a, **kw):
        raise RuntimeError("store down")
    monkeypatch.setattr(store, "create_import", broken)
    assert (await _create(client)).status_code == 500   # production's handler says it
    monkeypatch.setattr(store, "create_import", real)
    assert (await _create(client)).status_code == 201
    await h.until(1)


async def test_a_refresh_that_loses_its_claim_takes_no_slot(client, monkeypatch, held):
    """Review (pr-test-analyzer): claim_verdict said 'claimed', then claim_refresh lost the race
    (another request claimed it between): a 409, and no slot or place in line taken."""
    import asyncio
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    done = (await _connect(client)).json()   # a real refresh, run to its end
    _no_gap(monkeypatch)
    h = held(1)
    store = client._transport.app.state.session_store
    real = store.claim_refresh

    async def lost(*a, **kw):
        return "running"
    monkeypatch.setattr(store, "claim_refresh", lost)
    r = await asyncio.wait_for(client.post(f"/api/imports/{done['id']}/refresh"), 10)
    assert (r.status_code, r.json()["detail"]) == (409, _ti_busy("running"))
    monkeypatch.setattr(store, "claim_refresh", real)
    assert (await _create(client)).status_code == 201
    await h.until(1)


async def test_a_create_cancelled_takes_no_slot(client, monkeypatch, held):
    """Review (pr-test-analyzer): a client gone mid-request cancels the handler (CancelledError,
    a BaseException). The request takes no slot, so it releases nothing it never took."""
    import asyncio
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    h = held(1)
    store = client._transport.app.state.session_store
    real = store.create_import

    async def cancelled(*a, **kw):
        raise asyncio.CancelledError
    monkeypatch.setattr(store, "create_import", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await _create(client)
    monkeypatch.setattr(store, "create_import", real)
    assert (await _create(client)).status_code == 201
    await h.until(1)
    assert len(_slots_of(client).granted) == 1


async def test_last_12_months_moves_with_each_refresh(client, monkeypatch):
    """Senior audit m2: the window's first day was stored once, so a year on it held two."""
    import datetime as dt
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    body = (await _connect(client)).json()
    store = client._transport.app.state.session_store
    await store.set_import_window(body["id"], "u1", "2020-01-01")   # set long ago
    _no_gap(monkeypatch)
    later = Stripe([_sub(1)], [_inv(1)])
    serve(monkeypatch, later)
    await client.post(f"/api/imports/{body['id']}/refresh")
    await _settle(client)
    year = (dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=365)).isoformat()   # UTC day
    since = {q.get("created[gte]") for p, q in later.seen if p == "/v1/invoices"}
    assert since == {str(int(dt.datetime.fromisoformat(year).replace(
        tzinfo=dt.timezone.utc).timestamp()))}
    assert (await client.get(f"/api/imports/{body['id']}")).json()["window_from"] == year


async def test_last_12_months_is_a_year_back_and_off_clears_it(client, monkeypatch):
    """Retro 5.8c: the route took the local day and the refresh the UTC one, so an evening in
    New York stored one day and the next refresh another. One rule, by UTC; the clock is set to
    a moment where the two days differ."""
    import datetime as dt
    from connectors import imports as imp
    monkeypatch.setattr(imp, "_now", lambda: dt.datetime(2026, 11, 24, 4, 30, tzinfo=dt.timezone.utc))
    serve(monkeypatch, Stripe([_sub(1)], [_inv(1)]))
    body = (await _connect(client)).json()
    on = await client.put(f"/api/imports/{body['id']}/window", json={"last_12_months": True})
    assert on.json()["window_from"] == "2025-11-24"
    off = await client.put(f"/api/imports/{body['id']}/window", json={"last_12_months": False})
    assert off.json()["window_from"] is None
