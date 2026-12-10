"""Built-in facts and features (Rule Language sections 1.5, 1.6, 2)."""
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .keywords import BUILTINS, FEATURES, KEYS, OUT_TYPES, Feature
from .types import EvalContext

DHAKA = timezone(timedelta(hours=6))
MISSING = object()


def get_path(obj: Any, path: str):
    """Dotted path into an event. Returns MISSING if absent or null."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


def is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def same_value(a, b) -> bool:
    """Equality where values of different JSON types differ (bool != int)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if is_number(a) and is_number(b):
        return a == b
    return type(a) is type(b) and a == b


def typed_key(v):
    return ("bool" if isinstance(v, bool) else "num" if is_number(v) else type(v).__name__, v)


_ts_cache: dict = {}


def parse_ts(s) -> datetime:
    dt = _ts_cache.get(s)
    if dt is None:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=DHAKA)
        _ts_cache[s] = dt
    return dt


def _passes_filter(ev: dict, flt) -> bool:
    if flt is None:
        return True
    path, op, value = flt
    v = get_path(ev, path)
    if op == "missing":
        return v is MISSING
    if v is MISSING:
        return False
    if op == "eq":
        return same_value(v, value)
    if op == "gte":
        return is_number(v) and v >= value
    if op == "lte":
        return is_number(v) and v <= value
    raise ValueError(op)


def compute_feature(feat: Feature, event: dict, ctx: EvalContext):
    key_path = KEYS[feat.key]
    key_val = get_path(event, key_path)
    if key_val is MISSING:
        return None
    t = parse_ts(event["ts"])

    def qualifies(ev):
        if ev.get("type") not in feat.types:
            return False
        kv = get_path(ev, key_path)
        if kv is MISSING or not same_value(kv, key_val):
            return False
        return _passes_filter(ev, feat.filter)

    if feat.kind in ("last", "mins_since"):
        latest = None
        for ev in ctx.history:
            if qualifies(ev):
                latest = ev   # history is in seq order, so the last one is the latest
        if latest is None:
            return None
        if feat.kind == "last":
            v = get_path(latest, feat.field)
            return None if v is MISSING else v
        secs = (t - parse_ts(latest["ts"])).total_seconds()
        return int(secs // 60)

    lo = t - timedelta(minutes=feat.window)
    pool = []
    for ev in ctx.history:
        if qualifies(ev):
            ts = parse_ts(ev["ts"])
            if lo <= ts <= t:
                pool.append(ev)
    if feat.include_current and qualifies(event):
        pool.append(event)

    if feat.kind == "count":
        return len(pool)
    if feat.kind == "distinct":
        vals = set()
        for ev in pool:
            v = get_path(ev, feat.field)
            if v is not MISSING:
                vals.add(typed_key(v))
        return len(vals)
    if feat.kind == "sum":
        total = 0
        for ev in pool:
            v = get_path(ev, feat.field)
            if is_number(v):
                total += v
        return total
    if feat.kind == "max":
        nums = [v for v in (get_path(ev, feat.field) for ev in pool) if is_number(v)]
        return max(nums) if nums else None
    raise ValueError(feat.kind)


def compute_builtin(name: str, event: dict, ctx: EvalContext):
    etype = event.get("type")
    is_out = etype in OUT_TYPES
    is_transfer = etype == "TRANSFER"

    if name == "account.balance":
        return ctx.available_balance if is_out else None
    if name == "txn.hour":
        return parse_ts(event["ts"]).astimezone(DHAKA).hour if is_out else None
    if name == "txn.geo_is_home":
        if not is_out:
            return None
        geo = get_path(event, "geo")
        home = get_path(event, "customer.home_geo")
        if geo is MISSING or home is MISSING:
            return None
        return geo == home
    if name == "txn.amount_pct_of_monthly_avg":
        if not is_out:
            return None
        amt = get_path(event, "amount")
        avg = get_path(event, "customer.avg_monthly_out")
        if not is_number(amt) or not is_number(avg):
            return None
        return int((amt * 100) // max(1, avg))
    if not is_transfer:
        return None
    cp = event.get("counterparty")
    if not isinstance(cp, dict):
        return None
    if name == "counterparty.is_new":
        if "first_seen" not in cp:
            return None
        return cp["first_seen"] is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if not isinstance(fs, str):
            return None
        try:
            d0 = date.fromisoformat(fs)
        except ValueError:
            return None
        return (parse_ts(event["ts"]).astimezone(DHAKA).date() - d0).days
    payee = get_path(event, "counterparty.account_id")
    if payee is MISSING:
        return None
    if name == "counterparty.confirmed_fraud":
        return payee in ctx.confirmed_fraud_payees
    if name == "counterparty.mins_since_beneficiary_add":
        cust = get_path(event, "customer.id")
        latest = None
        for ev in ctx.history:
            if (ev.get("type") == "BENEFICIARY_ADD"
                    and same_value(get_path(ev, "customer.id"), cust)
                    and same_value(get_path(ev, "beneficiary.account_id"), payee)):
                latest = ev
        if latest is None:
            return None
        secs = (parse_ts(event["ts"]) - parse_ts(latest["ts"])).total_seconds()
        return int(secs // 60)
    return None


def compute_fact(name: str, event: dict, ctx: EvalContext):
    """Value of any fact keyword for this event; None means missing."""
    if name.startswith("event."):
        v = get_path(event, name[len("event."):])
        return None if v is MISSING else v
    if name in FEATURES:
        return compute_feature(FEATURES[name], event, ctx)
    if name in BUILTINS:
        return compute_builtin(name, event, ctx)
    return None   # not in the keyword table: always missing
