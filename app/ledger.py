"""Ledger for one night. The session calls apply exactly once, in seq order."""

import json
from collections import Counter

from .active_rules import ActiveRules
from .rules import EvalContext, evaluate
from .validate import EventError


def response(decision: str, reason: str = "NONE") -> dict:
    return {"decision": decision, "reason_codes": [reason], "matched_rules": [], "actions": []}


class Ledger:
    def __init__(self, config: dict):
        accounts = config["accounts"]
        self.balances = {a["account_id"]: a["balance"] for a in accounts}
        self.owners = {a["account_id"]: a["customer_id"] for a in accounts}
        self.frozen: set[str] = set()
        self.capacity = config["hold_capacity_per_hour"]
        self.holds_per_hour: Counter = Counter()
        self.open_holds: dict[int, dict] = {}
        self.transfer_payees: dict[int, str] = {}
        self.confirmed_fraud_payees: set[str] = set()
        self.history: list[dict] = []

    def validate_accounts(self, event: dict) -> None:
        if "amount" not in event:
            return
        account = event["account_id"]
        if account not in self.balances:
            raise EventError("UNKNOWN_ACCOUNT")
        if self.owners[account] != event["customer"]["id"]:
            raise EventError("INVALID_FIELD")
        if event.get("rail") == "INTERNAL":
            payee = event["counterparty"]["account_id"]
            if payee not in self.balances:
                raise EventError("UNKNOWN_ACCOUNT")
            if payee == account:
                raise EventError("INVALID_FIELD")

    def _credit_internal_payee(self, event: dict) -> None:
        if event.get("rail") == "INTERNAL":
            self.balances[event["counterparty"]["account_id"]] += event["amount"]

    def _resolve(self, verdict: dict) -> None:
        ref = verdict["ref_seq"]
        fraud = verdict["verdict"] == "FRAUD"
        if fraud and ref in self.transfer_payees:
            self.confirmed_fraud_payees.add(self.transfer_payees[ref])
        held = self.open_holds.pop(ref, None)
        if held is not None:
            if fraud:
                self.balances[held["account_id"]] += held["amount"]
            else:
                # The reservation already reduced the sender's available balance.
                self._credit_internal_payee(held)

    async def _outgoing(self, event: dict, rules: ActiveRules, deadline: float) -> dict:
        account = event["account_id"]
        amount = event["amount"]
        if account in self.frozen:
            body = response("DECLINE", "ACCOUNT_FROZEN")
            body["explanation"] = "Declined because the sender’s account is frozen."
            return body
        if self.balances[account] < amount:
            body = response("DECLINE", "INSUFFICIENT_FUNDS")
            body["explanation"] = "Declined because the available balance is below the payment amount."
            return body

        compiled = await rules.for_payment(deadline)
        context = EvalContext(
            history=self.history,
            available_balance=self.balances[account],
            confirmed_fraud_payees=self.confirmed_fraud_payees,
        )
        result = evaluate(compiled, event, context)
        body = {
            "decision": result.decision,
            "reason_codes": result.reason_codes,
            "matched_rules": result.matched_rules,
            "facts": result.facts,
            "actions": [],
        }
        # ts is validated as a whole-second Dhaka timestamp. Include the date.
        hour = event["ts"][:13]
        if body["decision"] == "HOLD":
            if self.holds_per_hour[hour] >= self.capacity:
                body["decision"] = "APPROVE"
                body["reason_codes"] = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.holds_per_hour[hour] += 1
                self.open_holds[event["seq"]] = event

        decision = body["decision"]
        if decision == "DECLINE":
            if result.freeze:
                self.frozen.add(account)
                body["actions"].append({"type": "FREEZE", "account_id": account})
        else:
            self.balances[account] -= amount
            if decision == "APPROVE":
                self._credit_internal_payee(event)

        matches = ", ".join(body["matched_rules"]) or "the ruleset default"
        reasons = ", ".join(body["reason_codes"])
        if body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]:
            explanation = f"Approved because hourly analyst capacity was exhausted after HOLD by {matches}"
        else:
            explanation = f"{decision} by {matches} ({reasons})"
        if body["facts"]:
            facts = ", ".join(
                f"{key}={json.dumps(value, ensure_ascii=False)}"
                for key, value in body["facts"].items()
            )
            explanation += f"; facts: {facts}"
        body["explanation"] = explanation + "."
        return body

    async def apply(self, event: dict, rules: ActiveRules, deadline: float) -> dict:
        kind = event["type"]
        if kind in {"SALARY_CREDIT", "REMITTANCE_IN"}:
            self.balances[event["account_id"]] += event["amount"]
            body = response("APPROVE")
            body["explanation"] = "Incoming funds credited to the account."
        elif "amount" in event:
            body = await self._outgoing(event, rules, deadline)
        else:
            if kind == "ANALYST_VERDICT":
                self._resolve(event)
            body = response("ACK")
        if "amount" in event:
            body["balance_after"] = self.balances[event["account_id"]]
        if kind == "TRANSFER":
            self.transfer_payees[event["seq"]] = event["counterparty"]["account_id"]
        self.history.append(event)
        return body
