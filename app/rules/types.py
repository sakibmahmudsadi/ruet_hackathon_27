from dataclasses import dataclass, field
from typing import Any, Optional


class CompileError(Exception):
    """A ruleset could not be turned into exact rules."""


@dataclass
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict
    decision: str
    reason: str
    freeze: bool
    stop: bool
    text: str = ""


@dataclass
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list            # list[CompiledRule], already sorted by (priority, id)

    def enabled_rules(self):
        return [r for r in self.rules if r.enabled]


@dataclass
class EvalContext:
    """Built by the server for each money-out event at pipeline step 4."""
    history: list                      # valid, processed, non-duplicate events of this night, seq order, EXCLUDING current
    available_balance: Optional[int]   # available balance of event.account_id just before this event
    confirmed_fraud_payees: set = field(default_factory=set)


@dataclass
class EvalResult:
    decision: str                      # APPROVE | HOLD | DECLINE (before hold-capacity step)
    reason_codes: list
    matched_rules: list
    freeze: bool                       # True if any matched DECLINE rule has freeze
    facts: dict
