"""System prompt for translating one spoken rule into the exact rule language."""
from .keywords import FEATURES, Feature

_TYPE_NAMES = {
    "TRANSFER": "transfers", "MFS_CASHOUT": "MFS cash-outs", "CARD_TXN": "card payments",
    "BILL_PAY": "bill payments", "LOGIN": "logins", "DEVICE_CHANGE": "device changes",
    "SIM_SWAP": "SIM swaps", "PASSWORD_RESET": "password resets",
    "BENEFICIARY_ADD": "beneficiary adds",
}
_KEY_NAMES = {
    "account": "the same account (account_id)",
    "customer": "the same customer (customer.id)",
    "card": "the same card (card_id)",
    "device": "the same device (device_id)",
    "payee": "the same payee account (counterparty.account_id)",
}


def _filter_text(flt):
    if flt is None:
        return ""
    path, op, value = flt
    if path == "success":
        return " whose event.success equals " + ("true" if value else "false")
    if path == "amount" and op == "gte":
        return f" whose event.amount is at least {value}"
    if path == "amount" and op == "lte":
        return f" whose event.amount is at most {value}"
    if op == "missing":
        return f" whose event.{path} is missing or null"
    return f" with {path} {op} {value}"


def describe(f: Feature) -> str:
    types = ", ".join(_TYPE_NAMES.get(t, t) for t in f.types)
    key = _KEY_NAMES[f.key]
    flt = _filter_text(f.filter)
    cur = ("The current event also counts if it qualifies." if f.include_current
           else "The current event does not count.")
    win = f"whose time is in the {f.window} minutes before this event (both ends included)"
    if f.kind == "count":
        return f"Number of earlier {types} of {key}{flt}, {win}. {cur} 0 if none."
    if f.kind == "distinct":
        return f"Number of different values of event.{f.field} among the earlier {types} of {key}{flt}, {win}. {cur} 0 if none."
    if f.kind == "sum":
        return f"Sum of event.{f.field} over the earlier {types} of {key}{flt}, {win}. {cur} 0 if none."
    if f.kind == "max":
        return f"Largest event.{f.field} among the earlier {types} of {key}{flt}, {win}. {cur} Missing if none."
    if f.kind == "last":
        return f"The event.{f.field} of the latest earlier event among the {types} of {key}. Missing if none."
    if f.kind == "mins_since":
        return f"Whole minutes, rounded down, from the latest earlier event among the {types} of {key}{flt} to this event. Missing if none."
    return ""


EVENT_FIELDS = """\
event.type: the event type (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT)
event.amount: amount in whole Taka
event.account_id: the customer's own account
event.customer.id / .segment (STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL) / .age_band ("18-25","26-35","36-45","46-59","60+") / .account_age_days / .last_active_days / .avg_monthly_out / .home_geo
event.geo: where this event was made
event.device_id: the device used
event.rail: transfer rail, one of NPSB, BEFTN, RTGS, INTERNAL
event.memo: free text the customer wrote
event.counterparty.account_id / .bank / .name / .first_seen (date, or null if never paid)
event.agent_id: MFS agent
event.card_id, event.merchant.id, event.merchant.category, event.merchant.country, event.entry_mode (ONLINE, POS)
event.biller_category, event.source (who paid the salary), event.source_country (remittance origin)
event.success (login worked), event.old_device_id, event.new_device_id, event.method (password reset method)
event.beneficiary.account_id / .bank / .name, event.ref_seq, event.verdict (FRAUD, LEGIT)"""

BUILTINS_TEXT = """\
account.balance: what the customer could still spend from the account just before this event (integer)
txn.hour: hour a Dhaka clock showed when the event happened, 0-23 (integer)
txn.geo_is_home: whether the event's geo is exactly the customer's home geo (boolean)
txn.amount_pct_of_monthly_avg: floor(amount x 100 / max(1, avg_monthly_out)) (integer)
counterparty.is_new: whether this is a transfer to a payee this customer has never paid before (boolean)
counterparty.first_seen_days: how many days ago (Dhaka calendar) the customer first paid this payee (integer)
counterparty.confirmed_fraud: whether the bank's analysts have confirmed this payee as a fraudster (boolean)
counterparty.mins_since_beneficiary_add: full minutes since this customer last added this payee as a beneficiary (integer)"""


def _features_text():
    return "\n".join(f"{name}: {describe(f)}" for name, f in sorted(FEATURES.items()))


EXAMPLE_TEXT_1 = ("Decline it as an account takeover and freeze the account when three things come together: the "
                  "customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has "
                  "never paid before, and either the amount is at least 50000 Taka or this account already made at "
                  "least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes "
                  "before this one. Once that matches, don't check any further rules.")
EXAMPLE_OUT_1 = ('{"when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},'
                 '{"fact":"counterparty.is_new","op":"eq","value":true},'
                 '{"any":[{"fact":"event.amount","op":"gte","value":50000},'
                 '{"fact":"f.out_count_10m","op":"gte","value":1}]}]},'
                 '"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true,"stop":true}')
EXAMPLE_TEXT_2 = ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their "
                  "SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep "
                  "checking the rest.")
EXAMPLE_OUT_2 = ('{"when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},'
                 '{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},'
                 '"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false,"stop":false}')
EXAMPLE_TEXT_3 = ("Approve it with no fraud reason and keep checking the rest if it is not the case that the memo "
                  "contains any of these, ignoring case: \"gift\", \"lottery\", and the customer's risk score is "
                  "more than 70, and the payee's confirmed-fraud status is not equal to the number 1.")
EXAMPLE_OUT_3 = ('{"when":{"all":[{"not":{"fact":"event.memo","op":"contains_any","value":["gift","lottery"]}},'
                 '{"fact":"UNDEFINED.risk_score","op":"gt","value":70},'
                 '{"fact":"counterparty.confirmed_fraud","op":"neq","value":1}]},'
                 '"decision":"APPROVE","reason":"NONE","freeze":false,"stop":false}')


def system_prompt() -> str:
    return f"""You translate ONE bank fraud rule, spoken in English, into an exact JSON rule. Be literal and exact.

OUTPUT: only one JSON object, no prose, no code fences:
{{"when": <condition>, "decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false, "stop": true|false}}
condition = {{"fact": <keyword>, "op": <operator>, "value": <value>}} | {{"all": [condition,...]}} | {{"any": [condition,...]}} | {{"not": condition}}
reason = ACCOUNT_TAKEOVER | MULE_ACTIVITY | SOCIAL_ENGINEERING_SCAM | CARD_TESTING | DORMANT_REACTIVATION | NONE

OUTCOME WORDS: approve/hold/decline -> decision. "as an account takeover" ACCOUNT_TAKEOVER, "as mule activity" MULE_ACTIVITY,
"as a social engineering scam" SOCIAL_ENGINEERING_SCAM, "as card testing" CARD_TESTING, "as a dormant reactivation" DORMANT_REACTIVATION,
"with no fraud reason" NONE. "freeze the account" -> freeze true, otherwise false. "don't check any further rules" -> stop true;
"keep checking the rest" -> stop false.

OPERATORS:
- "X or more", "at least X" -> gte. "X or less", "no more than X" -> lte. "more than X" -> gt. "less than X" -> lt.
- "N minutes ago or less" for a minutes-since fact -> lte N.
- "equals"/"is" -> eq. "is not equal to", "is something other than" -> neq.
- "it is not the case that ..." -> {{"not": ...}} wrapping exactly the group it covers.
- "is missing or null" -> is_missing (value null).
- "is one of: a, b" -> in [a, b]. "is none of these: a" -> not_in [a]. Keep every element, in order.
- "contains any of these, ignoring case: ..." -> contains_any [..].
- An empty list "one of an empty list of values, which is never true" -> in []. "all of an empty list of conditions are met, which is always true" -> {{"all": []}}. "any one of an empty list" -> {{"any": []}}.
- Grouping: "both A and B", "all of these", "three things: ..." -> all. "either A or B", "any one of these" -> any. Respect nesting exactly.

VALUES:
- Numbers in digits exactly as said (may be negative, may be large). "Taka"/"minutes" are just units.
- Text in double quotes is a string value, copied exactly (case, spaces, Bangla kept).
- true/false are booleans; null is null.
- If the type is named, use that type: "the number 1" -> 1, "the string \\"7000\\"" -> "7000", even if it does not fit the fact.
- Plain-word enums map to the exact value: "sent by RTGS" -> event.rail eq "RTGS"; "elderly customers" -> event.customer.segment eq "ELDERLY";
  "aged 60 or more" -> event.customer.age_band eq "60+"; "online" -> event.entry_mode eq "ONLINE"; "an MFS cash-out" -> event.type eq "MFS_CASHOUT".

FACTS: link each phrase to exactly one keyword below, reading every detail (which events count, the key, the window in minutes,
whether the current event counts). Never compute or invent. If the text names something no keyword defines (a risk score, a window
the table does not have, e.g. failed logins in 50 minutes), use the fact "UNDEFINED.<short_name>"; it always reads as missing.
"A transfer to a payee they have never paid before" is counterparty.is_new eq true. Add only what the text says: no extra conditions.

EVENT FIELDS (any field of the current event by dotted path):
{EVENT_FIELDS}

BUILT-IN FACTS:
{BUILTINS_TEXT}

FEATURES ("outgoing payments" always means transfers, MFS cash-outs, card payments and bill payments):
{_features_text()}

EXAMPLES
Text: {EXAMPLE_TEXT_1}
JSON: {EXAMPLE_OUT_1}

Text: {EXAMPLE_TEXT_2}
JSON: {EXAMPLE_OUT_2}

Text: {EXAMPLE_TEXT_3}
JSON: {EXAMPLE_OUT_3}
"""
