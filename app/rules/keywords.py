"""Keyword table (Rule Language section 2) as data.

Features are described declaratively so one table drives both the
feature calculator and the compiler prompt.
"""
from dataclasses import dataclass, field
from typing import Optional

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
IN_TYPES = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_TYPES = OUT_TYPES + IN_TYPES

EVENT_TYPES = (
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
)

# Key name -> dotted path in the event.
KEYS = {
    "account": "account_id",
    "customer": "customer.id",
    "card": "card_id",
    "device": "device_id",
    "payee": "counterparty.account_id",
}


@dataclass(frozen=True)
class Feature:
    name: str
    kind: str                 # count | distinct | sum | max | last | mins_since
    types: tuple              # event types that count
    key: str                  # key in KEYS
    window: Optional[int] = None   # minutes; None for last / mins_since
    include_current: bool = False
    field: Optional[str] = None    # distinct / sum / max / last: the field read
    filter: Optional[tuple] = None  # (path, op, value) with op in eq, gte, lte, missing
    missing_if_none: bool = False   # max/last/mins_since: missing instead of 0


def _f(*a, **k):
    return Feature(*a, **k)


_FEATURES = [
    _f("f.agents_90m", "distinct", ("MFS_CASHOUT",), "account", 90, True, "agent_id"),
    _f("f.bills_20m", "count", ("BILL_PAY",), "account", 20),
    _f("f.card_30m", "count", ("CARD_TXN",), "card", 30),
    _f("f.card_cnt_5m", "count", ("CARD_TXN",), "card", 5),
    _f("f.card_count_10m", "count", ("CARD_TXN",), "card", 10),
    _f("f.card_max_120m", "max", ("CARD_TXN",), "card", 120, True, "amount", missing_if_none=True),
    _f("f.card_max_30m", "max", ("CARD_TXN",), "card", 30, False, "amount", missing_if_none=True),
    _f("f.card_txn_15m", "count", ("CARD_TXN",), "card", 15),
    _f("f.cash_count_60m", "count", ("MFS_CASHOUT",), "customer", 60),
    _f("f.cash_max_45m", "max", ("MFS_CASHOUT",), "account", 45, False, "amount", missing_if_none=True),
    _f("f.cashouts_10m", "count", ("MFS_CASHOUT",), "account", 10),
    _f("f.cp_senders_30m", "distinct", ("TRANSFER",), "payee", 30, True, "account_id"),
    _f("f.cust_amt_60m", "sum", ("TRANSFER", "LOGIN"), "customer", 60, False, "amount"),
    _f("f.dev_big_60m", "count", ("TRANSFER", "MFS_CASHOUT"), "device", 60, filter=("amount", "gte", 10000)),
    _f("f.dev_fail_30m", "count", ("LOGIN",), "device", 30, filter=("success", "eq", False)),
    _f("f.dev_people_60m", "distinct", ("LOGIN", "TRANSFER"), "device", 60, False, "customer.id"),
    _f("f.devices_60m", "distinct", ("LOGIN",), "customer", 60, False, "device_id"),
    _f("f.failed_25m", "count", ("LOGIN",), "customer", 25, filter=("success", "eq", False)),
    _f("f.last_memo", "last", ("TRANSFER",), "account", field="memo", missing_if_none=True),
    _f("f.last_out_memo", "last", ("TRANSFER", "MFS_CASHOUT"), "account", field="memo", missing_if_none=True),
    _f("f.last_reset_method", "last", ("PASSWORD_RESET",), "customer", field="method", missing_if_none=True),
    _f("f.mins_since_device_change", "mins_since", ("DEVICE_CHANGE",), "customer", missing_if_none=True),
    _f("f.mins_since_fail", "mins_since", ("LOGIN",), "customer", filter=("success", "eq", False), missing_if_none=True),
    _f("f.mins_since_login", "mins_since", ("LOGIN",), "customer", filter=("success", "eq", True), missing_if_none=True),
    _f("f.mins_since_out", "mins_since", OUT_TYPES, "account", missing_if_none=True),
    _f("f.mins_since_reset", "mins_since", ("PASSWORD_RESET",), "customer", missing_if_none=True),
    _f("f.mins_since_sim_swap", "mins_since", ("SIM_SWAP",), "customer", missing_if_none=True),
    _f("f.new_device", "last", ("DEVICE_CHANGE",), "customer", field="new_device_id", missing_if_none=True),
    _f("f.out_cnt_60m", "count", OUT_TYPES, "account", 60),
    _f("f.out_new_sum_90m", "sum", ("TRANSFER",), "account", 90, False, "amount",
       filter=("counterparty.first_seen", "missing", None)),
    _f("f.out_sum_30m_inc", "sum", OUT_TYPES, "account", 30, True, "amount"),
    _f("f.payers_60m", "distinct", ("TRANSFER",), "payee", 60, False, "account_id"),
    _f("f.senders_15m", "distinct", ("TRANSFER",), "payee", 15, True, "account_id"),
    _f("f.senders_to_cp_60m", "distinct", ("TRANSFER",), "payee", 60, True, "account_id"),
    _f("f.small_card_10m", "count", ("CARD_TXN",), "card", 10, filter=("amount", "lte", 100)),
    _f("f.tr_max_60m", "max", ("TRANSFER",), "account", 60, False, "amount", missing_if_none=True),
]
for _n in (20, 30, 45, 60):
    _FEATURES.append(_f(f"f.failed_logins_{_n}m", "count", ("LOGIN",), "customer", _n,
                        filter=("success", "eq", False)))
for _n in (10, 15, 20, 25, 30):
    _FEATURES.append(_f(f"f.out_count_{_n}m", "count", OUT_TYPES, "account", _n))
for _n in (15, 30, 60, 90):
    _FEATURES.append(_f(f"f.out_sum_{_n}m", "sum", OUT_TYPES, "account", _n, False, "amount"))

FEATURES = {f.name: f for f in _FEATURES}

BUILTINS = (
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
)

DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = ("ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE")
OPERATORS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing")


def is_known_fact(name: str) -> bool:
    """True for every keyword the table defines. Anything else reads as missing."""
    return name in FEATURES or name in BUILTINS or name.startswith("event.")
