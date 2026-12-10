"""Condition evaluation and ruleset evaluation (Rule Language sections 1.2-1.4)."""
import unicodedata

from .features import compute_fact, is_number, same_value
from .types import CompiledRuleset, EvalContext, EvalResult

# How several matching rules combine. The spec does not spell this out;
# these switches let us flip quickly if the Participant Guidelines say otherwise.
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
DEDUP_REASONS = True


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(op: str, fact, value) -> bool:
    """fact is None when missing or null."""
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False
    if op == "eq":
        return same_value(fact, value)
    if op == "neq":
        if not _same_type(fact, value):
            return False
        return not same_value(fact, value)
    if op in ("gt", "gte", "lt", "lte"):
        if not (is_number(fact) and is_number(value)):
            return False
        return {"gt": fact > value, "gte": fact >= value,
                "lt": fact < value, "lte": fact <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(same_value(fact, el) for el in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fact, str) or not isinstance(value, list):
            return False
        f = _norm(fact)
        return any(isinstance(el, str) and _norm(el) in f for el in value)
    return False   # unknown operator


def _same_type(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if is_number(a) and is_number(b):
        return True
    return type(a) is type(b)


def eval_cond(cond, event, ctx, cache: dict) -> bool:
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(eval_cond(c, event, ctx, cache) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, event, ctx, cache) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], event, ctx, cache)
    name = cond.get("fact")
    if not isinstance(name, str):
        return False
    if name not in cache:
        cache[name] = compute_fact(name, event, ctx)
    return eval_leaf(cond.get("op"), cache[name], cond.get("value"))


def facts_read(cond, out: list):
    """Fact names a condition reads, in first-seen order."""
    if not isinstance(cond, dict):
        return
    for k in ("all", "any"):
        if k in cond:
            for c in cond[k]:
                facts_read(c, out)
            return
    if "not" in cond:
        facts_read(cond["not"], out)
        return
    name = cond.get("fact")
    if isinstance(name, str) and name not in out:
        out.append(name)


def evaluate(rs: CompiledRuleset, event: dict, ctx: EvalContext) -> EvalResult:
    cache: dict = {}
    matched = []
    for rule in rs.enabled_rules():
        if eval_cond(rule.when, event, ctx, cache):
            matched.append(rule)
            if rule.stop:
                break

    # Facts: every feature and built-in fact any enabled rule reads (never event.*).
    from .keywords import is_known_fact
    names: list = []
    for rule in rs.enabled_rules():
        facts_read(rule.when, names)
    facts = {}
    for n in names:
        if n.startswith("event.") or not is_known_fact(n):
            continue
        if n not in cache:
            cache[n] = compute_fact(n, event, ctx)
        facts[n] = cache[n]

    if not matched:
        return EvalResult(rs.default_decision, [rs.default_reason or "NONE"], [], False, facts)

    decision = max((r.decision for r in matched), key=lambda d: SEVERITY.get(d, 0))
    reasons = []
    for r in matched:
        # Organizer clarification: only reasons of matched rules whose decision is the winning one.
        if r.decision != decision or r.reason == "NONE":
            continue
        if DEDUP_REASONS and r.reason in reasons:
            continue
        reasons.append(r.reason)
    if not reasons:
        reasons = ["NONE"]
    freeze = any(r.decision == "DECLINE" and r.freeze for r in matched)
    return EvalResult(decision, reasons, [r.id for r in matched], freeze, facts)
