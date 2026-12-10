# Night Watch

Night Watch is an HTTPS service that watches a bank's night of events and decides, in real time, whether each
payment is approved, held or declined. Analysts write fraud rules in plain English. The service translates them
into exact rules with language models and applies them to every event.

**Live:** https://night-watch-ruet-goiu.onrender.com

## Endpoints

| Method | Path | What it does |
|---|---|---|
| `GET` | `/health` | Returns `200 {"status": "ok"}` |
| `POST` | `/decide` | Takes one event of a session (a "night") and returns the decision |

## How the app works

### 1. A night is a session

Every `session_id` is one night. It starts with `SESSION_START`, which sets up the accounts, their balances and
the night's settings. All of the night's state lives in memory: balances, holds, frozen accounts, history and
active rules. Each session has its own lock, so two nights never interfere, even when they use the same
account ids.

### 2. Events are applied in order

Events carry a `seq` number and are always applied in `seq` order, whatever order they arrive in.

- **Out of order:** an early arrival (4 before 3) waits in a reorder buffer until its turn comes.
- **Lost event:** if a `seq` never arrives, the service waits for the gap timeout (1500 ms), skips it and moves on.
  A late copy of a skipped or already-used `seq` gets `409 STALE_SEQ`.
- **Duplicate:** an event with the same session, `seq` and payload returns exactly the first answer, even if the
  rules have changed since. `received_at` may differ. The same `seq` with a different payload gets
  `409 PAYLOAD_MISMATCH`.
- **Invalid event:** a bad event gets `400` with one error code, such as `MISSING_FIELD`, `INVALID_FIELD`,
  `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT` or `MALFORMED_JSON`. It does not use up its `seq`.

### 3. Deciding a payment

Each payment goes through these steps:

1. **Money in:** credit the account and APPROVE.
2. **Frozen account:** DECLINE with `ACCOUNT_FROZEN`.
3. **Not enough available balance:** DECLINE with `INSUFFICIENT_FUNDS`.
4. **Rule engine:** evaluate the active rules (section 4).
5. **Hold capacity:** each Dhaka-time hour has a limited number of holds. When it is full, a HOLD becomes an
   APPROVE with `HOLD_CAPACITY_EXCEEDED`.
6. **Freeze:** if the final decision is DECLINE and a matching DECLINE rule asks for it, the account is frozen.
7. **Money effect:** debit the account, place a hold, or credit the receiver of an internal transfer.

### 4. The rule engine

- **Conditions:** a rule's condition is a tree of `all`, `any` and `not` groups, with leaves
  `{fact, op, value}`.
- **Operators:** `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any` and `is_missing`.
  `contains_any` ignores case and Unicode normalization.
- **Strict types:** booleans are not numbers, and a missing fact makes the leaf false.
- **Facts** come from the event itself, from built-in facts (such as the local hour, or whether the payee is new),
  or from behaviour features computed over the night's history. Examples: payments in the last 60 minutes,
  distinct payers in a window, the largest cash-out, minutes since a password reset.
- **Order:** rules run in order of (priority, id). A matching `stop` rule ends evaluation.
- **Several matching rules:** the strictest decision wins (DECLINE > HOLD > APPROVE).
  - `reason_codes` lists only the reasons of matching rules with the winning decision.
  - `matched_rules` lists every matching rule.
  - `facts` shows the value of every fact the rules read.

### 5. Turning English rules into exact rules

When a `RULES_UPDATE` arrives with rules written in English:

1. **Two translations in parallel.** Two different language models translate each rule into the exact rule
   format. The system prompt is built from the official keyword table and the wording conventions.
2. **Compare.** Both translations are put in a canonical form (sorted, simplified, unknown facts marked) and
   compared. If they agree, the rule is used.
3. **Tie-breaker.** If they disagree, a third model decides.
4. **Fallback chains.** Each channel has an ordered list of providers and models. If one fails or is slow, the
   next is tried. Free models come first.
5. **Cache.** Translations are cached by rule text, so a repeated rule costs nothing.
6. **Never stuck.** The update is always acknowledged.
   - The acknowledgement waits up to 6 s for compiling, which then finishes in the background. Payments wait for
     it within their own time limit.
   - A rule that cannot be translated is skipped. If the whole update fails, the previous rules stay active.

### 6. Analyst verdicts

- **FRAUD** releases a held payment. On a transfer, it also marks the payee, so later transfers to that payee
  see `counterparty.confirmed_fraud = true`.
- **LEGIT** captures the hold. For an internal transfer, it credits the receiver.

## Run it

Requires Python 3.13+.

```bash
pip install -r requirements.txt
cp .env.example .env        # fill in the model API keys
uvicorn app.main:app --port 8000 --workers 1
```

Use one worker only, because all state is in memory.

With Docker:

```bash
docker build -t nightwatch .
docker run --env-file .env -p 8000:8000 nightwatch
```

The variables are described in `.env.example`:

- **Endpoints:** Command Code and OpenRouter base URLs and keys.
- **Channel chains:** `LLM_CHAIN_1`, `LLM_CHAIN_2`, `LLM_CHAIN_TIE` and `LLM_CHAIN_TAIL`, each a list of
  `provider:model`.
- **Limits:** `LLM_TIMEOUT` (default 5 s) and `LLM_MAX_TOKENS` (default 4000).

## Code map

| File | Role |
|---|---|
| `app/main.py` | HTTP endpoints `/health` and `/decide` |
| `app/validate.py` | Event validation and error codes |
| `app/session.py` | Per-night ordering, reorder buffer, gap timeout, duplicates |
| `app/ledger.py` | Balances, holds, freezes, hold capacity, verdicts |
| `app/active_rules.py` | Swapping in new rules while compiling, with bounded waits |
| `app/rules/compiler.py` | English → exact rules: two models, tie-breaker, fallback chains, cache |
| `app/rules/prompt.py` | System prompt built from the keyword table |
| `app/rules/engine.py` | Rule evaluation: operators, order, stop, decision, reasons |
| `app/rules/features.py` | Behaviour features and built-in facts |
| `app/rules/keywords.py` | The keyword table: facts, features, decisions, reasons, operators |

## Stack and credits

- **Libraries and tools:** Python, FastAPI, Pydantic, Uvicorn, httpx, Docker, hosted on Render.
- **Models:** Meta Muse Ember 1.1, DeepSeek V4.1 Flash and MiniMax M4, served through OpenRouter and Command Code.
