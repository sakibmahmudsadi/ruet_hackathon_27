"""Validate the wire schema before admitting a delivery to a session."""

import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError


class EventError(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def timestamp(value: str) -> str:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+06:00", value):
        raise ValueError("expected a Bangladesh timestamp in whole seconds")
    datetime.fromisoformat(value)
    return value


def calendar_date(value: str) -> str:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("expected a calendar date")
    date.fromisoformat(value)
    return value


Timestamp = Annotated[str, AfterValidator(timestamp)]
CalendarDate = Annotated[str, AfterValidator(calendar_date)]
Positive = Annotated[int, Field(gt=0)]
Nonnegative = Annotated[int, Field(ge=0)]


class WireModel(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)


class Customer(WireModel):
    id: str
    segment: Literal["STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"]
    age_band: Literal["18-25", "26-35", "36-45", "46-59", "60+"]
    account_age_days: Nonnegative
    last_active_days: Nonnegative
    avg_monthly_out: Nonnegative
    home_geo: str


class Payee(WireModel):
    account_id: str
    bank: str
    name: str


class Counterparty(Payee):
    first_seen: CalendarDate | None  # Required key, nullable value.


class Merchant(WireModel):
    id: str
    category: str
    country: str


class Account(WireModel):
    account_id: str
    customer_id: str
    balance: Nonnegative


class DefaultRule(WireModel):
    decision: Literal["APPROVE", "HOLD", "DECLINE"]
    reason: str


class Rule(WireModel):
    id: str
    priority: int
    enabled: bool
    text: str


class Ruleset(WireModel):
    version: str
    default: DefaultRule
    rules: list[Rule]


class Config(WireModel):
    night_start: Timestamp
    night_end: Timestamp
    hold_capacity_per_hour: Nonnegative
    gap_timeout_ms: Nonnegative
    accounts: list[Account]
    rules: Ruleset


class Event(WireModel):
    session_id: str
    seq: Positive
    ts: Timestamp
    received_at: Timestamp
    type: str


class Start(Event):
    config: Config


class Update(Event):
    rules: Ruleset


class Verdict(Event):
    ref_seq: Positive
    verdict: Literal["LEGIT", "FRAUD"]


class CustomerEvent(Event):
    customer: Customer


class Login(CustomerEvent):
    device_id: str
    geo: str
    success: bool


class DeviceChange(CustomerEvent):
    old_device_id: str
    new_device_id: str


class PasswordReset(CustomerEvent):
    method: str


class BeneficiaryAdd(CustomerEvent):
    beneficiary: Payee


class Money(CustomerEvent):
    account_id: str
    amount: Positive


class Transfer(Money):
    rail: Literal["NPSB", "BEFTN", "RTGS", "INTERNAL"]
    device_id: str
    geo: str
    counterparty: Counterparty
    memo: str | None = None


class Cashout(Money):
    agent_id: str
    geo: str
    memo: str | None = None


class Card(Money):
    card_id: str
    merchant: Merchant
    entry_mode: Literal["ONLINE", "POS"]


class Bill(Money):
    biller_category: str


class Salary(Money):
    source: str


class Remittance(Money):
    source_country: str


SCHEMAS = {
    "SESSION_START": Start,
    "RULES_UPDATE": Update,
    "SESSION_END": Event,
    "LOGIN": Login,
    "SIM_SWAP": CustomerEvent,
    "DEVICE_CHANGE": DeviceChange,
    "PASSWORD_RESET": PasswordReset,
    "BENEFICIARY_ADD": BeneficiaryAdd,
    "ANALYST_VERDICT": Verdict,
    "TRANSFER": Transfer,
    "MFS_CASHOUT": Cashout,
    "CARD_TXN": Card,
    "BILL_PAY": Bill,
    "SALARY_CREDIT": Salary,
    "REMITTANCE_IN": Remittance,
}


def validate(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise EventError("MALFORMED_JSON")
    kind = raw.get("type")
    if kind is None:
        raise EventError("MISSING_FIELD")
    if not isinstance(kind, str):
        raise EventError("INVALID_FIELD")
    if kind not in SCHEMAS:
        raise EventError("UNKNOWN_TYPE")
    try:
        event = SCHEMAS[kind].model_validate(raw)
    except ValidationError as error:
        for problem in error.errors(include_url=False):
            if problem["type"] == "missing" or problem["input"] is None:
                raise EventError("MISSING_FIELD") from error
        raise EventError("INVALID_FIELD") from error

    if event.received_at < event.ts:
        raise EventError("INVALID_FIELD")
    if isinstance(event, Start):
        if event.seq != 1 or event.config.night_end < event.config.night_start:
            raise EventError("INVALID_FIELD")
        accounts = event.config.accounts
        if len({a.account_id for a in accounts}) != len(accounts):
            raise EventError("INVALID_FIELD")
    return event.model_dump(exclude_unset=True)
