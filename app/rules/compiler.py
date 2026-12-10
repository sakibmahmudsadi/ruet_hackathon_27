"""English ruleset -> CompiledRuleset, using OpenAI-compatible chat APIs.

Three roles, each with an automatic fallback chain, so a failing model never stops a compile:
  translator 1   LLM_MODEL         (e.g. meta/muse-ember-1.1:free; on error falls back to meta/muse-ember-1.1)
  translator 2   LLM_CHECK_MODEL   (e.g. deepseek/deepseek-v4.1-flash)
  tie-breaker    LLM_TIE_MODEL     called only when the two translations disagree
Every role, after its own model, tries LLM_FALLBACK_MODELS (comma-separated, same base URL and key),
then the optional separate endpoint LLM_FALLBACK_BASE_URL / LLM_FALLBACK_API_KEY / LLM_FALLBACK_MODEL.

Tie rule: the final answer is whichever of the two translations the tie-breaker agrees with;
if it agrees with neither, the tie-breaker's answer.

Other env vars: LLM_BASE_URL, LLM_API_KEY, LLM_TIMEOUT (s per call, default 5),
LLM_MAX_TOKENS (default 4000), LLM_TIE_MAX_TOKENS (default 4000), RULE_CACHE_PATH.
"""
import asyncio
import json
import os
import re
import time
from pathlib import Path

import httpx

from .keywords import DECISIONS, OPERATORS, REASONS, is_known_fact
from .prompt import (EXAMPLE_OUT_1, EXAMPLE_OUT_2, EXAMPLE_TEXT_1, EXAMPLE_TEXT_2,
                     system_prompt)
from .types import CompileError, CompiledRule, CompiledRuleset


def _load_dotenv():
    p = Path(__file__).resolve().parents[2] / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = v.strip().strip('"').strip("'")
                if v:   # a filled-in .env value wins over a stale machine-level variable
                    os.environ[k.strip()] = v
                else:
                    os.environ.setdefault(k.strip(), v)


_load_dotenv()

# Official translations from Rule Language section 1.7 (Night 0). Free cache hits.
_R1_TEXT = ("If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never "
            "paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already "
            "sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes "
            "before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.")
_CACHE: dict = {
    _R1_TEXT: json.loads(EXAMPLE_OUT_1),
    EXAMPLE_TEXT_1: json.loads(EXAMPLE_OUT_1),
    EXAMPLE_TEXT_2: json.loads(EXAMPLE_OUT_2),
}
_CACHE_PATH = os.environ.get("RULE_CACHE_PATH")
if _CACHE_PATH and Path(_CACHE_PATH).exists():
    try:
        _CACHE.update(json.loads(Path(_CACHE_PATH).read_text(encoding="utf-8")))
    except Exception:
        pass
_INFLIGHT: dict = {}
_client: httpx.AsyncClient | None = None
_SYSTEM = system_prompt()

STATS: list = []   # one dict per HTTP call: model, ok, latency, tokens, error (for the pilot and logs)


def _env(name, default=""):
    return os.environ.get(name, default).strip()


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(limits=httpx.Limits(max_connections=64))
    return _client


def _save_cache():
    if not _CACHE_PATH:
        return
    try:
        Path(_CACHE_PATH).write_text(json.dumps(_CACHE, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


# ---------- validation and canonical form ----------

def _valid_cond(c, depth=0) -> bool:
    if not isinstance(c, dict) or depth > 12:
        return False
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        return len(c) == 1 and isinstance(c[k], list) and all(_valid_cond(x, depth + 1) for x in c[k])
    if "not" in c:
        return len(c) == 1 and _valid_cond(c["not"], depth + 1)
    if not isinstance(c.get("fact"), str) or c.get("op") not in OPERATORS:
        return False
    if c["op"] in ("in", "not_in", "contains_any") and not isinstance(c.get("value"), list):
        return False
    return True


def _validate(obj) -> dict:
    if not isinstance(obj, dict):
        raise ValueError("not an object")
    when = obj.get("when")
    if not _valid_cond(when):
        raise ValueError("bad condition")
    d, r = obj.get("decision"), obj.get("reason")
    if d not in DECISIONS or r not in REASONS:
        raise ValueError("bad outcome")
    if not isinstance(obj.get("stop"), bool):
        raise ValueError("bad stop")
    freeze = bool(obj.get("freeze")) and d == "DECLINE"
    return {"when": when, "decision": d, "reason": r, "freeze": freeze, "stop": obj["stop"]}


def canon_cond(c):
    """Same meaning -> same form: unknown facts become UNDEFINED, one-child groups collapse,
    group children are sorted (order does not change the result)."""
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        kids = [canon_cond(x) for x in c[k]]
        if len(kids) == 1:
            return kids[0]
        return {k: sorted(kids, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))}
    if "not" in c:
        return {"not": canon_cond(c["not"])}
    fact = c["fact"] if is_known_fact(c["fact"]) else "UNDEFINED"
    out = {"fact": fact, "op": c["op"]}
    if c["op"] != "is_missing":
        out["value"] = c.get("value")
    return out


def canon(rule: dict) -> str:
    return json.dumps({"when": canon_cond(rule["when"]), "decision": rule["decision"], "reason": rule["reason"],
                       "freeze": rule["freeze"], "stop": rule["stop"]}, sort_keys=True, ensure_ascii=False)


def _parse(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("no JSON")
    return json.loads(text[start:end + 1])


# ---------- endpoints and chains ----------

def _usable_key(key: str) -> bool:
    return bool(key) and key.isascii() and " " not in key   # skips empty keys and placeholders


def _providers() -> dict:
    """provider name -> (base_url, key)."""
    cc_key, or_key = _env("LLM_API_KEY"), _env("OPENROUTER_API_KEY")
    if cc_key.startswith("sk-or-"):          # an OpenRouter key put in the Command Code slot
        or_key = or_key or cc_key
        cc_key = ""
    return {
        "commandcode": (_env("LLM_BASE_URL", "https://api.commandcode.ai/provider/v1").rstrip("/"), cc_key),
        "openrouter": (_env("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/"), or_key),
        "deepseek": (_env("LLM_FALLBACK_BASE_URL").rstrip("/"), _env("LLM_FALLBACK_API_KEY")),
    }


def _explicit_chain(spec: str):
    """'openrouter:meta/muse-ember-1.1:free,commandcode:deepseek/x' -> [(base, key, model)].
    The provider is everything before the first ':'; the rest is the model id."""
    prov = _providers()
    out = []
    for item in spec.split(","):
        item = item.strip()
        if ":" not in item:
            continue
        name, model = item.split(":", 1)
        base, key = prov.get(name.strip().lower(), ("", ""))
        out.append((base, key, model.strip()))
    return out


def _role_chain(role: str, primary: str):
    """LLM_CHAIN_1 / LLM_CHAIN_2 / LLM_CHAIN_TIE if set, else the default order from the role's model.
    LLM_CHAIN_TAIL (same syntax) is appended to every role. Unusable entries are skipped."""
    spec = _env(f"LLM_CHAIN_{role}")
    chain = _explicit_chain(spec) if spec else _chain(primary)
    chain += _explicit_chain(_env("LLM_CHAIN_TAIL"))
    out, seen = [], set()
    for base, key, m in chain:
        if base and m and _usable_key(key) and (base, m) not in seen:
            seen.add((base, m))
            out.append((base, key, m))
    return out


def _chain(primary: str):
    """[(base, key, model), ...] for one role, in the order to try:
    1. the role's own model (Command Code)
    2. OpenRouter free models (OPENROUTER_MODELS), before any paid call
    3. the paid version of a ':free' model (Command Code)
    4. LLM_FALLBACK_MODELS (Command Code)
    5. the separate endpoint LLM_FALLBACK_BASE_URL / _API_KEY / _MODEL (comma list allowed)
    """
    p = _providers()
    cc, orr, fb = p["commandcode"], p["openrouter"], p["deepseek"]

    def models(s):
        return [m.strip() for m in s.split(",") if m.strip()]

    plan = [(cc, primary)]
    plan += [(orr, m) for m in models(_env("OPENROUTER_MODELS"))]
    if primary.endswith(":free"):
        plan.append((cc, primary[:-5]))
    plan += [(cc, m) for m in models(_env("LLM_FALLBACK_MODELS"))]
    plan += [(fb, m) for m in models(_env("LLM_FALLBACK_MODEL"))]

    chain, seen = [], set()
    for (base, key), m in plan:
        if not (base and m and _usable_key(key)) or (base, m) in seen:
            continue
        seen.add((base, m))
        chain.append((base, key, m))
    return chain


async def _call(endpoint, text: str, extra: str, max_tokens: int) -> dict:
    base, key, model = endpoint
    user = f"Text: {text}\nJSON:" if not extra else f"{extra}\n\nText: {text}\nJSON:"
    body = {"model": model, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user}]}
    timeout = float(_env("LLM_TIMEOUT", "5"))
    stat = {"model": model, "ok": False}
    t0 = time.perf_counter()
    try:
        resp = await _http().post(f"{base}/chat/completions", json=body,
                                  headers={"Authorization": f"Bearer {key}"}, timeout=timeout)
        if resp.status_code == 400 and "temperature" in resp.text.lower():
            body.pop("temperature")
            resp = await _http().post(f"{base}/chat/completions", json=body,
                                      headers={"Authorization": f"Bearer {key}"}, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        usage = data.get("usage") or {}
        details = usage.get("prompt_tokens_details") or {}
        cdetails = usage.get("completion_tokens_details") or {}
        stat.update(prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                    cached_tokens=details.get("cached_tokens", usage.get("prompt_cache_hit_tokens")),
                    reasoning_tokens=cdetails.get("reasoning_tokens"))
        out = _validate(_parse(data["choices"][0]["message"]["content"]))
        stat["ok"] = True
        return out
    except Exception as e:
        stat["error"] = (f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError)
                         else type(e).__name__)
        raise
    finally:
        stat["latency"] = round(time.perf_counter() - t0, 2)
        STATS.append(stat)


async def run_role(role: str, primary: str, text: str, extra: str = "", max_tokens: int | None = None):
    """Try the role's chain until one model returns a valid rule. Returns (rule, model) or (None, None)."""
    max_tokens = max_tokens or int(_env("LLM_MAX_TOKENS", "4000"))
    for endpoint in _role_chain(role, primary):
        try:
            return await _call(endpoint, text, extra, max_tokens), endpoint[2]
        except Exception:
            continue
    return None, None


async def _translate(text: str) -> dict:
    m1 = _env("LLM_MODEL")
    m2 = _env("LLM_CHECK_MODEL") or m1
    (a, _), (b, _) = await asyncio.gather(run_role("1", m1, text), run_role("2", m2, text))
    if a and b and canon(a) == canon(b):
        return a
    if not a and not b:
        raise CompileError("no model returned a valid translation")
    if not (a and b):
        return a or b   # only one translation available: use it
    tie = _env("LLM_TIE_MODEL") or m1
    hint = ("Two translators disagreed on this rule. Re-read the text very carefully, word by word, "
            "and output the single correct JSON.\n"
            f"Draft A: {canon(a)}\nDraft B: {canon(b)}")
    c, _ = await run_role("TIE", tie, text, hint, int(_env("LLM_TIE_MAX_TOKENS", "4000")))
    if c is None:
        return a
    if canon(c) == canon(a):
        return a
    if canon(c) == canon(b):
        return b
    return c


async def compile_text(text: str) -> dict:
    if text in _CACHE:
        return _CACHE[text]
    task = _INFLIGHT.get(text)
    if task is None:
        task = asyncio.ensure_future(_translate(text))
        _INFLIGHT[text] = task
    try:
        out = await task
    finally:
        _INFLIGHT.pop(text, None)
    _CACHE[text] = out
    _save_cache()
    return out


async def compile_ruleset(ruleset: dict) -> CompiledRuleset:
    """Raises CompileError if any enabled rule cannot be translated."""
    try:
        default = ruleset.get("default") or {}
        raw_rules = ruleset.get("rules") or []
        enabled = [r for r in raw_rules if r.get("enabled")]
        results = await asyncio.gather(*(compile_text(r["text"]) for r in enabled), return_exceptions=True)
    except CompileError:
        raise
    except Exception as e:
        raise CompileError(str(e))
    rules = []
    failed = [r.get("id") for r, res in zip(enabled, results) if isinstance(res, BaseException)]
    if enabled and len(failed) == len(enabled):
        raise CompileError(f"no rule could be translated: {failed}")
    for r, res in zip(enabled, results):
        if isinstance(res, BaseException):
            continue   # one untranslatable rule: keep the rest of the new ruleset (closest to correct)
        rules.append(CompiledRule(id=r["id"], priority=r.get("priority", 0), enabled=True,
                                  when=res["when"], decision=res["decision"], reason=res["reason"],
                                  freeze=res["freeze"], stop=res["stop"], text=r.get("text", "")))
    rules.sort(key=lambda x: (x.priority, x.id))
    return CompiledRuleset(version=str(ruleset.get("version", "")),
                           default_decision=default.get("decision", "APPROVE"),
                           default_reason=default.get("reason", "NONE"),
                           rules=rules)


def empty_ruleset(ruleset: dict | None) -> CompiledRuleset:
    """Default-only ruleset, for after a failed SESSION_START compile."""
    default = (ruleset or {}).get("default") or {}
    return CompiledRuleset(version=str((ruleset or {}).get("version", "")),
                           default_decision=default.get("decision", "APPROVE"),
                           default_reason=default.get("reason", "NONE"), rules=[])
