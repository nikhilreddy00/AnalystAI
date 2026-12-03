"""Which rows a number reads (rows_for, entity rows, ended records) and the marker columns
added to the frame analysis code gets."""
from __future__ import annotations

import functools

import pandas as pd

from .pack import Pack, ROW_KIND_COLUMN, _day, _snapshot_column, defaults_pack, pack_for
from .detect import currency_note, main_currency, row_kinds, superseded
from .spell import _ended, _ended_undated, _spell_events, has_spell, window
from .kpi import counted, stock_rows


@functools.lru_cache(maxsize=1)
def _currency_headers() -> frozenset[str]:
    """Every header some pack names as a currency (6b C8: the packs' own, never a hand copy)."""
    from .pack import load_packs
    return frozenset(h for p in load_packs() for r in p.roles.values() if r.kind == "currency"
                     for h in r.headers)


# ("unit" isn't one: a unit price, a unit cost are money)
_NOT_MONEY_WORDS = frozenset("count counts qty quantity units number num score rate pct percent "
                              "percentage ratio age days hours minutes tenure weight".split())


@functools.lru_cache(maxsize=1)
def _not_money_headers() -> frozenset[str]:
    """Every header some pack names as a count, a rate or a number: never money."""
    from .pack import load_packs
    return frozenset(h for p in load_packs() for r in p.roles.values()
                     if r.kind in ("count", "rate", "number") for h in r.headers)


def money_header(column: str) -> bool:
    """A column no role names, beside a currency column, is money (P58-47: fail-closed, a cut
    is said; a sum across currencies is silent) unless its header says it isn't: one a pack
    names as a count, rate or number, or a word of those (quantity, units, count, rate, score,
    days …; 6b C1: R2 had it the other way round, and Stripe's Amount Due summed every currency)."""
    from .pack import normalize_header
    header = normalize_header(str(column))
    return header not in _not_money_headers() and not set(header.split("_")) & _NOT_MONEY_WORDS


def _one_currency(df: pd.DataFrame, contract, column: str) -> tuple[pd.DataFrame, str]:
    """rows_for without a pack's conventions (6b S15: P58-47 sat behind the strong-pack gate, and
    'B = 2,020.00' added 20 USD to 2,000 CAD). A currency is the data's unit, not a domain's: a
    number beside a currency column of 2+ codes is read in the main one, said. The currency
    column: the contract's role (a weak match has roles), else a header of this allow list. A
    role the weakly matched pack names as no money (a count) keeps every row (P58-60)."""
    if column not in df.columns or not pd.api.types.is_numeric_dtype(df[column]):
        return df, ""
    roles = {r: c for r, c in (contract.roles if contract else {}).items() if c in df.columns}
    if "currency" not in roles:
        from .pack import normalize_header
        found = next((c for c in df.columns if normalize_header(str(c)) in _currency_headers()),
                     None)
        if found is None:
            return df, ""
        roles = {**roles, "currency": found}
    weak = pack_for(contract.domain) if contract is not None and contract.domain else None
    role = next((r for r, c in roles.items() if c == column), None)
    money = weak.roles[role].kind == "money" if weak and role in weak.roles else money_header(column)
    if not money:
        return df, ""
    cut = main_currency(df, roles)
    if not cut.other:
        return df, ""
    return df[cut.keep], currency_note(cut.code, cut.other, cut.unnamed) + "."


def version_roles(pack: Pack | None) -> set[str]:
    """The roles of a version chain (a claim's line and adjustment number): labels, never measures."""
    return {*pack.version_key, *([pack.version_order] if pack.version_order else [])} if pack else set()


def version_grain(contract) -> tuple[list[str], str] | None:
    """(the version chain's key columns, its order column) in this data (a strong match), or None:
    one row is one key at one order value (a claim and claimant at one valuation)."""
    pack = defaults_pack(contract)
    keys = [contract.roles[r] for r in (pack.version_key if pack else []) if r in contract.roles]
    order = contract.roles.get(pack.version_order) if pack and pack.version_order else None
    return (keys, order) if keys and order else None


def with_row_kind(df: pd.DataFrame, contract) -> tuple[pd.DataFrame, str | None]:
    """The frame with each row's kind as a column (sale, return, refunded, cancel, test,
    non_product), for code the model writes: it filters on the column, never re-derives the
    rules (the analysis smoke run kept 12 test orders it had been told to leave out). The name
    never replaces a column of the user's; no pack: the frame unchanged."""
    pack = pack_for(contract.domain) if contract is not None else None
    if pack is None:
        return df, None
    name = next(n for n in (ROW_KIND_COLUMN, f"_{ROW_KIND_COLUMN}", f"pack_{ROW_KIND_COLUMN}")
                if n not in df.columns)   # never a user's own column
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    # the row's kind only: its currency is its own column (6a code review: 'other_currency'
    # written over the kind hid a foreign test order once a count kept every currency)
    out = df.assign(**{name: row_kinds(df, roles, pack).map(pack.code)})
    return with_spell_events(out, pack, roles), name


def spell_event_columns(pack: Pack) -> tuple[str, str, str, str, str]:
    """THE names of the spell markers in the model's frame, from the pack's words: (start event
    date, end event date, end in window, in force now, ended with no date)."""
    w = pack.spell.words
    return (f"{w.start}_event_date", f"{w.end}_event_date", f"{w.end}_in_window", "in_force_now",
            w.unknown)


def in_force_counted(df: pd.DataFrame, roles: dict[str, str], pack: Pack, as_of) -> pd.Index:
    """THE rows in force at `as_of` that the stock tile counts (kpi.stock_rows): the model's
    in_force_now marker and a level by group (MRR or pay by segment, utils._in_force_rows) read
    this, never their own copy (Domain 6 insight gate: MRR by segment added trials, test
    accounts and EUR)."""
    return stock_rows(df, roles, pack, as_of).index


def with_spell_events(df: pd.DataFrame, pack: Pack, roles: dict[str, str]) -> pd.DataFrame:
    """On spell data, the product's own events as columns for code the model writes: each
    spell's first row carries its hire (start) date, its last row its exit date (the end date,
    or on snapshots the first snapshot the person is missing from), up to the as-of; blank on
    every other row. Counting a window's exits is then counting rows with an end event date in
    it, by the row's own department (where the person left from): the model never re-derives a
    vanished leaver (Domain 5 smoke: it counted only dated exits, 20 of 49)."""
    if not has_spell(pack, roles):
        return df
    start_col, end_col, window_col, now_col, unknown_col = names = spell_event_columns(pack)
    if any(c in df.columns for c in names):
        return df
    w = window(pack, df, roles)
    if w is None:
        return df
    as_of, lo = w.as_of, w.lo
    counted = stock_rows(df, roles, pack).index   # the stock tile's people (kpi.stock_rows)
    out = df.copy()
    for col, which in ((start_col, "starts"), (end_col, "ends")):
        rows, when = _spell_events(df, roles, pack, which, as_of)
        keep = rows.index.isin(counted)
        rows, when = rows[keep], when[keep]
        out[col] = pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns]")
        out.loc[rows.index, col] = when.astype("datetime64[ns]")
        if which == "ends":   # the window the facts name (12 months to the as-of): marked, so a
            # model never forgets to filter it (Domain 5 gate: hr-1 counted every exit ever)
            out[window_col] = (out[col] > lo).map({True: "yes", False: ""})
        out[col] = out[col].dt.strftime("%Y-%m-%d")
    out[unknown_col] = _ended_undated(df, roles, pack).map({True: "yes", False: ""})
    # who is in force, in any currency (one meaning: 6a code review); the brief says a money figure
    # keeps only the main currency's rows (smoke saas-6: MRR is summed over this marker)
    out[now_col] = ""
    out.loc[in_force_counted(df, roles, pack, as_of), now_col] = "yes"
    return out


def rows_for(df: pd.DataFrame, contract, column: str,
             full: pd.DataFrame | None = None) -> tuple[pd.DataFrame, str]:
    """(rows, how): THE rows every answer, chart and drill-down of `column` reads (plan v2 R1:
    one entry point; tests/test_one_definition.py guards it). On a strong-matched pack's additive
    money or count column (or a number a KPI sums: weight): sale and return rows in the main
    currency, as its tiles count them; a level (a balance) keeps every row with its value blanked
    where the row is left out, so `utils.aggregate` / `latest_rows` judge each entity's latest row
    first. A count of rows BY a column reads `count_rows`. Anything else: every row, no note."""
    pack = defaults_pack(contract)
    if pack is None:   # no pack, a weak match, no contract: every row, but money in one currency
        return _one_currency(df, contract, column)
    role = next((r for r, c in contract.roles.items() if c == column), None)
    if role and pack.roles[role].over_time == "last" and (gone := ended_records(df, contract)).any():
        # a spell's snapshot row past its end (its exit record) holds no one: its level is
        # blank, so latest_rows never averages a leaver in (Domain 5 gate: hr-8)
        return df.assign(**{column: df[column].where(~gone)}), \
            f"{int(gone.sum()):,} {pack.spell.words.end} records ({pack.spell.words.after_end}) " \
            f"hold no {column}."
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    # (a pack's derived column, transit_days on the model's frame, is named after its role: no
    # currency of its own; P58-47's first draft cut it)
    if pack and role is None and column not in pack.roles and column in df.columns \
            and pd.api.types.is_numeric_dtype(df[column]) and money_header(column):
        # a number no role names, beside a currency column: in the row's currency, never added
        # across currencies (fail-closed: P58-47, Stripe's Total and Amount Paid beside Subtotal)
        cut = main_currency(df, roles)
        if cut.other:   # only the currency cut: never a pack's note naming filters it didn't apply
            return df[cut.keep], currency_note(cut.code, cut.other, cut.unnamed) + "."
        return df, ""
    if not (role and counted(pack, role)):
        return df, ""
    keep, currency = main_currency(df, roles)[:2]
    if pack.roles[role].kind != "money":   # a currency is money's unit: units, counts and weights
        keep, currency = pd.Series(True, index=df.index), None   # keep every currency (money_kpi)
    # `full`: the whole data when `df` is a filtered part of it (a row's kind can depend on rows
    # outside the part: a claim line replaced later)
    kinds = row_kinds(full, roles, pack).reindex(df.index) if full is not None \
        and df.index.isin(full.index).all() else row_kinds(df, roles, pack)
    kept = keep & kinds.isin(["sale", "return"])
    if kept.all():
        return df, ""
    # a level (a balance) keeps every row, its value blank where the row is left out: each
    # account's latest row is judged first (a loan charged off this month is out, never its last
    # month's balance; utils.latest_rows), exactly as the tiles do (KPI.at latest)
    out = df.assign(**{column: df[column].where(kept)}) if pack.roles[role].over_time == "last" \
        else df[kept]
    return out, pack.say("money_rows_note", currency=f" in {currency}" if currency else "",
                              n=f"{int((~kept).sum()):,}")


def kind_labels(pack: Pack) -> set[str]:
    """The roles whose values name a row's kind (GLOSSARY Kind-deciding column): the status, the
    currency, a non-product code, a version's void code. A breakdown by one shows those kinds."""
    return {"status", "currency", *pack.non_product, *pack.version_void}


def count_rows(df: pd.DataFrame, contract, by: str, full: pd.DataFrame | None) -> tuple[pd.DataFrame, str]:
    """(rows, what was left out): THE rows a count of rows by `by` reads, from the model's code or a
    generic chart (D7-19; GLOSSARY Counted record): the rows a count tile reads (`KPI.rows`
    default, sale), in every currency (a count has no currency: money_kpi), except the kinds `by`
    itself names: a Status breakdown keeps its cancelled rows (Kind-deciding column). The
    kinds are judged as if `by` were not there; on `full`, the whole data, when `df` is a part of
    it (None on purpose: `df` is the whole). No pack: every row, no note."""
    pack = defaults_pack(contract)
    if pack is None:
        return df, ""
    roles = {r: c for r, c in contract.roles.items() if c in df.columns}
    own = next((r for r, c in roles.items() if c == by), None)
    # only a column whose values NAME a kind puts it back (a status, a void code, a non-product
    # code); an id, a test marker or a version order never does (a claim id keeps its chain)
    judged = {r: c for r, c in roles.items() if r != own or r not in kind_labels(pack)}
    whole = full if full is not None and df.index.isin(full.index).all() else df
    kinds = row_kinds(whole, judged, pack).reindex(df.index)
    kept = kinds.eq("sale")
    left = kinds[~kept].value_counts()
    words = [f"{n:,} {pack.row_labels.get(k) or pack.code(k).replace('_', ' ')}" for k, n in left.items()]
    # a spell's snapshot row past its end holds no one (hr-8, as rows_for), unless the count is
    # by the column whose values say it (a Status breakdown shows its exits)
    if own not in kind_labels(pack) and (gone := ended_records(df, contract) & kept).any():
        kept &= ~gone
        words.append(f"{int(gone.sum()):,} {pack.spell.words.end} records "
                     f"({pack.spell.words.after_end})")
    out, said = df[kept], [f"Left out, as the tiles count: {', '.join(words)}."] if words else []
    # a record's rows (a subscription's prices, an order's lines) carry its own fields on each:
    # a count by one of them counts records, once each; by a field its rows differ in, rows
    # (P58-46: 8 active rows for 7 active subscriptions)
    record = pack.record_key(roles)
    key = roles.get(record or "")
    if key and by in out.columns and key != by:
        keyed = out[key].notna().to_numpy()
        per = out[keyed].groupby(out[key].to_numpy()[keyed])[by].nunique(dropna=False)
        # by position, never by label: a frame's labels may repeat (code review #10)
        repeat = out[key].duplicated().to_numpy() & keyed
        if len(per) and per.max() <= 1 and repeat.any():
            out = out[~repeat]
            said.append(f"Counted once per {record} ({key}): {int(repeat.sum()):,} more rows of "
                        f"the same {record}.")
    return out, " ".join(said)


def ended_records(df: pd.DataFrame, contract) -> pd.Series:
    """True on a spell's snapshot rows that record its end: dated on or after its end date, or
    with an `ended` status and no end date (the state rule _in_force applies); all False
    elsewhere (rosters, packs without a spell)."""
    pack = defaults_pack(contract)
    none = pd.Series(False, index=df.index)
    roles = {r: c for r, c in contract.roles.items() if c in df.columns} if pack else {}
    snap = _snapshot_column(pack, roles) if pack and pack.spell else None
    if not snap or not has_spell(pack, roles):
        return none
    return _ended(df, roles, pack, _day(df[snap]))


def snapshot_entity(contract, columns) -> tuple[list[str], str] | None:
    """(entity columns, time column) when the data is snapshots: a level's (a balance's)."""
    lv = next((c for c in (contract.columns if contract is not None else [])
               if c.aggregation in ("last", "first") and c.aggregation_by and c.aggregation_time
               and all(x in columns for x in [*c.aggregation_by, c.aggregation_time])), None)
    return (lv.aggregation_by, lv.aggregation_time) if lv else None


def entity_rows(df: pd.DataFrame, contract) -> pd.DataFrame:
    """Rows for a statistic over entities (a correlation) on snapshot data: each entity's latest
    snapshot (any kind first), then only rows the tiles count (on the books, main currency);
    every snapshot would count an account 14 times. An account that stopped reporting keeps its
    last row (dropping it would bias toward survivors). Not snapshot data: the frame without a
    version chain's earlier versions (a claim's earlier valuations; none without a chain).
    Mirrored in the analysis sandbox's built-in correlation."""
    ent = snapshot_entity(contract, df.columns)
    if ent is None:
        return df[~superseded(df, contract)] if contract is not None else df
    from agents.utils import snapshot_rows
    rows = snapshot_rows(df, ent[0], ent[1], current=False)
    pack = defaults_pack(contract)   # row kinds on a strong match only, as rows_for
    if pack is None:
        return rows
    roles = {r: c for r, c in contract.roles.items() if c in rows.columns}
    keep = main_currency(rows, roles).keep
    return rows[keep & row_kinds(rows, roles, pack).isin(["sale", "return"])]
