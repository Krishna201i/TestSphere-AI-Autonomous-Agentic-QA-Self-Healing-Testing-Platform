# Full Coverage, Plan 1 of 4: The AI Layer — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make every model call measured, given room to think and answer, bounded by its caller's deadline, throttled per provider, and hedged when a provider is slow, so that parallel AI units (plans 2–4) can fan out safely.

**Architecture:** Five small modules in `backend/agents/llm/`, each hooked at one point: telemetry and per-provider slots around the HTTP call in `APIProvider.generate`; reasoning control in `APIProvider._build_payload`; deadlines read by the session's retry loop, the chain, and the HTTP timeout; hedging inside `ChainProvider.generate`. Callers opt in by setting `LLMRequest.reasoning` and wrapping work in `deadline.within(seconds)`.

**Tech Stack:** Python 3.11, asyncio, httpx (tests: `httpx.MockTransport`), pydantic v2, pytest + pytest-asyncio.

**Spec:** `docs/superpowers/specs/2026-12-04-full-coverage-parallel-runs-design.md`, §1 ("The AI layer first").

## Roadmap (one plan each, written when the previous one has landed)

1. **This plan:** the AI layer.
2. **Units, checkpoints, resume, turns, quota pause** (spec §2, §5–§8): the unit runner with AI and browser pools, idempotency keys, checkpoints in a run sub-collection, the crash-injection CI test, turn-taking, and pause-on-quota (`LLM_MAX_TOKENS_PER_RUN` removed). The browser tab count N is measured on the instance here.
3. **Full discovery** (spec §3): the crawl, URL patterns, the structure fingerprint (SimHash), the trap rule.
4. **Lifting the caps** (spec §4, §9): stage by stage, each behind the generation gate, plus the report's coverage section.

## Global Constraints

- No change under `frontend/`.
- No new dependencies (standard library, httpx and pydantic only).
- Commits authored as Krishna201i; no Co-Authored-By or Claude attribution; on `main`; never create branches; never push without the owner's go-ahead (a push deploys).
- `ruff check .` passes; the coverage gate stays at `fail_under = 88`; no test touches the network.
- Run tests from `backend/`. Heavy suites with `-n 2` at most (the PC runs out of memory).
- Existing exception types and handlers keep working: new errors subclass existing ones.

## Review Focus

1. **A provider that rejects `reasoning_effort` (HTTP 400 naming it)** must be asked again without it, not fail the call. Test: Task 2, `test_a_model_that_refuses_reasoning_effort_is_asked_again_without_it`.
2. **A call that starts after its deadline has passed** must fail at once with `LLMTimeoutError`, without an HTTP request. Test: Task 3, `test_a_spent_deadline_fails_before_any_request`.
3. **The losing request of a hedge** is cancelled: its provider must not be benched, and no failure is recorded for it. Test: Task 5, `test_the_hedge_loser_is_cancelled_not_benched`.
4. **All slots for a provider are busy and the deadline passes while waiting:** `LLMTimeoutError`, not a hang. Test: Task 4, `test_waiting_for_a_slot_respects_the_deadline`.
5. **A provider that omits `usage` or its token details:** telemetry records zeros and never raises. Test: Task 1, `test_a_response_without_usage_is_recorded_as_zeros`.

---

### Task 1: Telemetry — every call measured

**Files:**
- Create: `backend/agents/llm/telemetry.py`
- Modify: `backend/agents/llm/schemas.py` (`LLMUsage`), `backend/agents/llm/providers/api.py` (`_parse_response`, `generate`), `backend/app/api/system.py` (`_llm_facts`)
- Test: `backend/tests/test_llm_telemetry.py`

**Interfaces:**
- Produces:
  - `LLMUsage.reasoning_tokens: int = 0` (from `usage.completion_tokens_details.reasoning_tokens`).
  - `telemetry.CallRecord` (frozen dataclass): `provider: str, model: str, latency_ms: int, prompt_tokens: int, reasoning_tokens: int, answer_tokens: int, finish_reason: str, outcome: str` (`"ok"` or the exception class name).
  - `telemetry.record(call: CallRecord) -> None`: logs one line on logger `testsphere.llm` in the form `llm call provider=… model=… ms=… prompt=… reasoning=… answer=… finish=… outcome=…`, and appends to a per-provider window of the last `WINDOW = 100` calls.
  - `telemetry.p90_ms(provider: str) -> float | None` (None below `MIN_SAMPLES = 10` successful calls).
  - `telemetry.stats() -> dict[str, dict]`: per provider, `{"calls": int, "ok_rate": float, "p50_ms": int | None, "p90_ms": int | None}`.
  - `telemetry.reset() -> None` (tests).

- [ ] **Step 1: Write the failing tests** in `tests/test_llm_telemetry.py` (autouse fixture calls `telemetry.reset()`; reuse `_completion` / `MockTransport` style from `tests/test_api_provider.py`):

```python
def test_every_call_is_logged_with_its_tokens(caplog): ...
    # usage {"prompt_tokens": 50, "completion_tokens": 20, "completion_tokens_details": {"reasoning_tokens": 700}}
    # -> one record: "provider=groq" "prompt=50" "reasoning=700" "answer=20" "finish=stop" "outcome=ok"
def test_a_failed_call_is_logged_with_its_error_name(caplog): ...   # 429 -> "outcome=LLMRateLimitError"
def test_a_response_without_usage_is_recorded_as_zeros(caplog): ... # no "usage" key -> prompt=0 reasoning=0 answer=0
def test_stats_give_success_rate_and_latency_percentiles():
    for ms in range(1, 21): telemetry.record(CallRecord("groq", "m", ms * 100, 0, 0, 0, "stop", "ok"))
    telemetry.record(CallRecord("groq", "m", 50, 0, 0, 0, "stop", "LLMTimeoutError"))
    s = telemetry.stats()["groq"]
    assert s["calls"] == 21 and round(s["ok_rate"], 2) == 0.95 and s["p90_ms"] == 1800
def test_p90_needs_ten_successful_calls(): ...  # 9 ok calls -> None; 10th -> a number
def test_signed_in_system_info_shows_provider_stats(): ...
    # chain entries in GET /api/system (signed in) carry "stats" for their provider name
```

- [ ] **Step 2: Run and confirm they fail** — `python -m pytest -q tests/test_llm_telemetry.py` → FAIL (no module `agents.llm.telemetry`).

- [ ] **Step 3: Implement.** `telemetry.py` with a `threading.Lock` and `dict[str, deque[CallRecord]]` (process-wide, like `chain._benched_until`); percentiles by nearest-rank over successful calls only. In `APIProvider.generate`, time the whole call with `time.monotonic()` and `record` in a `try/finally`: on success the response's usage, on an `LLMError` its class name; **`asyncio.CancelledError` is not recorded** (a cancelled hedge is not a failure). Parse `reasoning_tokens` in `_parse_response` with `.get()` at each level. In `system._llm_facts`, add `"stats": telemetry.stats().get(link.name)` to each chain entry, and `"stats": telemetry.stats().get("api")` for a single provider (its label).

- [ ] **Step 4: Run** `python -m pytest -q tests/test_llm_telemetry.py tests/test_api_provider.py tests/test_llm_chain.py` → all pass.

- [ ] **Step 5: Commit** — `git add backend/agents/llm/telemetry.py backend/agents/llm/schemas.py backend/agents/llm/providers/api.py backend/app/api/system.py backend/tests/test_llm_telemetry.py && git commit -m "feat: every model call is measured: provider, time, thinking and answer tokens"`

---

### Task 2: Reasoning control — room to think and to answer

**Files:**
- Modify: `backend/agents/llm/schemas.py` (`LLMRequest`), `backend/agents/llm/config.py` (`ChainLink`, `chain_link`, `LLMConfig`), `backend/agents/llm/providers/api.py` (`__init__`, `_build_payload`, `generate`), `backend/agents/llm/providers/chain.py` (link construction)
- Modify callers: `app/services/test_studio.py`, `app/services/flow_suggest.py`, `agents/planner/planner.py:426`, `agents/explorer/explorer.py:159`, `agents/healer/llm_healing_evaluator.py:103`, `agents/analyzer/analyzer.py:736` → `reasoning="low"`; `app/pipeline/ai_fix.py:215` → `reasoning="medium"`
- Test: `backend/tests/test_llm_reasoning.py`

**Interfaces:**
- Produces:
  - `LLMRequest.reasoning: Literal["low", "medium", "high"] | None = None` (None: the model's default, nothing sent).
  - `config.REASONING_ALLOWANCE = {"low": 1024, "medium": 8192, "high": 24576}` (Vertex AI's mapping for `reasoning_effort`).
  - `ChainLink.reasoning_param: str | None = None`; `chain_link("gemini")` and `chain_link("groq")` set `"reasoning_effort"`; both NVIDIA links stay None (Nemotron's thinking is off via `chat_template_kwargs`, as now).
  - `LLMConfig.reasoning_param: str | None` from env `LLM_REASONING_PARAM` (for `LLM_PROVIDER=api|local`; default unset).
  - `APIProvider(..., reasoning_param: str | None = None)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_llm_reasoning.py` (capture the request body via `MockTransport`):

```python
def test_a_reasoning_model_gets_the_effort_and_room_on_top_of_the_answer():
    # reasoning_param="reasoning_effort", LLMRequest(prompt="p", max_tokens=1800, reasoning="low")
    assert body["reasoning_effort"] == "low" and body["max_tokens"] == 1800 + 1024
def test_a_model_without_a_reasoning_parameter_gets_neither():
    # reasoning_param=None -> "reasoning_effort" not in body and body["max_tokens"] == 1800
def test_no_reasoning_asked_sends_nothing_extra():
    # reasoning=None -> no "reasoning_effort", max_tokens unchanged
def test_a_model_that_refuses_reasoning_effort_is_asked_again_without_it():
    # first response 400 {"error": {"message": "Unknown parameter: reasoning_effort"}}, then 200
    # -> answer returned; second body has no "reasoning_effort" and max_tokens == 1800
def test_the_chain_sends_reasoning_effort_only_to_gemini_and_groq(): ...  # via chain_link() and ChainProvider
def test_structured_callers_ask_for_low_reasoning():
    # Studio draft request (FakeLLM capturing the request) has reasoning == "low"
```

- [ ] **Step 2: Run and confirm they fail** — `python -m pytest -q tests/test_llm_reasoning.py` → FAIL (`reasoning` is not a field).

- [ ] **Step 3: Implement.** In `_build_payload`: when `request.reasoning` and `self._reasoning_param`, set `payload[self._reasoning_param] = request.reasoning` and add `REASONING_ALLOWANCE[request.reasoning]` to `max_tokens`. Add `_reasoning_refused(response, payload) -> bool` beside `_json_mode_refused` (a 400 whose detail contains `"reasoning"` while the payload carries the parameter); on it, drop the parameter, restore the answer-only `max_tokens`, and post once more, as the JSON-mode fallback does. The chain passes `reasoning_param=link.reasoning_param` to each link's `APIProvider`; the factory passes `config.reasoning_param` for `api`/`local`. Set `reasoning=` at each caller listed above.

- [ ] **Step 4: Run** `python -m pytest -q tests/test_llm_reasoning.py tests/test_api_provider.py tests/test_llm_chain.py tests/app/test_test_studio.py tests/app/test_studio_long_descriptions.py` → all pass.

- [ ] **Step 5: Commit** — `git commit -m "feat: model calls say how much to think, with room for the thinking on top of the answer"` (with the files above).

---

### Task 3: Deadlines flow down

**Files:**
- Create: `backend/agents/llm/deadline.py`
- Modify: `backend/agents/llm/client.py` (`LLMClientSession.generate` retry loop), `backend/agents/llm/providers/api.py` (`generate`: httpx timeout), `backend/agents/llm/providers/chain.py` (`generate`), `backend/app/services/test_studio.py` (`draft_with_model`)
- Test: `backend/tests/test_llm_deadline.py`

**Interfaces:**
- Produces:
  - `deadline.within(seconds: float) -> contextlib.AbstractContextManager[None]`: sets the context's deadline to `min(current, now + seconds)` (a nested call can only shorten it), restored on exit. Uses a `contextvars.ContextVar[float | None]`, so tasks started inside inherit it.
  - `deadline.remaining() -> float | None` (None: no deadline).
  - `deadline.check(provider: str) -> float | None`: raises `LLMTimeoutError("No time left before the caller's deadline.", provider=provider)` when `remaining() <= 0`, else returns `remaining()`.

- [ ] **Step 1: Write the failing tests** in `tests/test_llm_deadline.py`:

```python
def test_within_only_ever_shortens_the_deadline(): ...   # within(10) then within(60) inside -> remaining() <= 10
async def test_a_spent_deadline_fails_before_any_request():
    # with within(0): session.generate -> LLMTimeoutError, MockTransport saw 0 requests
async def test_the_http_timeout_is_the_time_left(): ...   # with within(2), a transport sleeping 5 s -> LLMTimeoutError in < 3 s
async def test_no_retry_starts_after_the_deadline(): ...  # max_retries=2, provider times out once at ~1 s under within(1.5) -> 1 attempt
async def test_a_rate_limit_wait_longer_than_the_time_left_raises_now():
    # 429 with Retry-After: 30 under within(5) -> LLMRateLimitError at once, no 30 s sleep
async def test_the_chain_stops_trying_providers_when_time_is_up(): ...  # first link slow past the deadline -> later links never called
async def test_tasks_started_inside_inherit_the_deadline(): ...  # asyncio.gather of two calls under within(1)
```

- [ ] **Step 2: Run and confirm they fail** — `python -m pytest -q tests/test_llm_deadline.py` → FAIL (no module `agents.llm.deadline`).

- [ ] **Step 3: Implement.** Session loop: `deadline.check(...)` before each attempt; before the rate-limit sleep, raise the error if `retry_after >= remaining`. `APIProvider.generate`: `httpx.AsyncClient(timeout=min(config.timeout, remaining))` when a deadline is set, and `deadline.check` first. Chain: `deadline.check("chain")` before each link. `draft_with_model`: wrap its body in `with deadline.within(timeout):` and take each part's `asyncio.wait_for` timeout from `deadline.remaining()`; the hand-kept `deadline`/`loop.time()` arithmetic goes.

- [ ] **Step 4: Run** `python -m pytest -q tests/test_llm_deadline.py tests/test_llm_client.py tests/test_llm_client_session.py tests/test_llm_chain.py tests/app/test_studio_long_descriptions.py` → all pass.

- [ ] **Step 5: Commit** — `git commit -m "feat: a caller's deadline bounds every retry, provider and request below it"`

---

### Task 4: Per-provider concurrency slots

**Files:**
- Create: `backend/agents/llm/slots.py`
- Modify: `backend/agents/llm/providers/api.py` (`generate`), `.env.example` (document `LLM_CONCURRENCY`)
- Test: `backend/tests/test_llm_slots.py`

**Interfaces:**
- Consumes: `deadline.remaining()` (Task 3).
- Produces:
  - `slots.DEFAULT_CONCURRENCY = 3`; env `LLM_CONCURRENCY` like `gemini=3,groq=4,nvidia-gemma=2` overrides per provider name.
  - `slots.slot(provider: str) -> contextlib.AbstractAsyncContextManager[None]`: holds one of the provider's slots (an `asyncio.Semaphore` per provider per event loop, kept in a `weakref.WeakKeyDictionary` keyed by loop, the pattern of `engine/browser.py:_browser_slots`); waiting is bounded by `deadline.remaining()` and raises `LLMTimeoutError` when it runs out.
  - `slots.free(provider: str) -> bool`: a slot is free right now (used by hedging).

- [ ] **Step 1: Write the failing tests** in `tests/test_llm_slots.py`:

```python
async def test_no_more_than_the_limit_run_at_once():
    # LLM_CONCURRENCY="groq=2", 5 calls through a transport that records concurrent in-flight requests -> max 2
async def test_each_provider_has_its_own_limit(): ...      # gemini busy does not block groq
async def test_waiting_for_a_slot_respects_the_deadline():
    # limit 1, one call holding the slot 5 s; a second under within(0.3) -> LLMTimeoutError in < 1 s
def test_free_says_whether_a_slot_is_open_now(): ...
def test_a_malformed_concurrency_setting_falls_back_to_the_default(): ...  # "groq=x,=3" -> 3, logged warning
```

- [ ] **Step 2: Run and confirm they fail** — `python -m pytest -q tests/test_llm_slots.py` → FAIL.

- [ ] **Step 3: Implement** `slots.py`; in `APIProvider.generate` wrap the HTTP exchange in `async with slots.slot(self._label)`. Telemetry's `latency_ms` (Task 1) starts once the slot is held: time spent queueing for a slot is not the provider's latency.

- [ ] **Step 4: Run** `python -m pytest -q tests/test_llm_slots.py tests/test_api_provider.py tests/test_llm_chain.py` → all pass.

- [ ] **Step 5: Commit** — `git commit -m "feat: each AI provider has a limit on calls at once, so parallel work queues instead of drawing 429s"`

---

### Task 5: Hedging slow providers in the chain

**Files:**
- Modify: `backend/agents/llm/providers/chain.py` (`ChainProvider.generate`)
- Test: `backend/tests/test_llm_hedging.py`

**Interfaces:**
- Consumes: `telemetry.p90_ms(name)` (Task 1), `slots.free(name)` (Task 4), `deadline.check` (Task 3).
- Produces: `chain.HEDGE_DEFAULT_S = 20.0`, `chain.HEDGE_MIN_S = 5.0`, `chain.HEDGE_MAX_S = 30.0`; `chain.hedge_delay(name: str) -> float` = `p90_ms(name) / 1000` clamped to `[HEDGE_MIN_S, HEDGE_MAX_S]`, or `HEDGE_DEFAULT_S` when `p90_ms` is None.

Rules (the tests pin each):
- Ask the current provider. If it answers or fails within `hedge_delay(current)`, proceed as today (answer, or record the failure, bench, and move on).
- If it is still running after that delay, and the next not-benched provider has `slots.free(...)`, ask that one too: **at most one hedge per call**. The first valid answer wins; the other request is cancelled. If one of the two fails, keep waiting for the other. If both fail, record both and continue down the chain from the provider after them, without hedging again.
- A cancelled loser is neither benched nor recorded as a failure.
- No hedge when the next provider has no free slot, or when no other provider is ready.

- [ ] **Step 1: Write the failing tests** in `tests/test_llm_hedging.py` (a `MockTransport` handler that `await asyncio.sleep(delay_by_model[model])`; monkeypatch `chain.hedge_delay` to 0.1 s for speed):

```python
async def test_a_fast_provider_is_not_hedged(): ...         # first answers in 0.05 s -> 1 request
async def test_a_slow_provider_is_hedged_and_the_faster_answer_wins():
    # gemma 2 s, nemotron 0.1 s -> answer from nemotron in < 0.5 s; 2 requests
async def test_the_hedge_loser_is_cancelled_not_benched():
    # as above -> benched_for("nvidia-gemma") == 0 and telemetry has no failure for it
async def test_only_one_hedge_per_call(): ...               # gemma and nemotron both slow -> groq not asked while they run
async def test_when_both_fail_the_chain_continues_after_them(): ...  # gemma slow-then-500, nemotron 500 -> groq answers
async def test_no_hedge_when_the_next_provider_has_no_free_slot(): ...
def test_hedge_delay_follows_the_providers_p90_within_bounds(): ...  # p90 2 s -> 5.0; 12 s -> 12.0; 90 s -> 30.0; unknown -> 20.0
```

- [ ] **Step 2: Run and confirm they fail** — `python -m pytest -q tests/test_llm_hedging.py` → FAIL.

- [ ] **Step 3: Implement** in `ChainProvider.generate` with `asyncio.create_task` and `asyncio.wait(..., return_when=FIRST_COMPLETED)`; cancel and await the loser before returning, so no request outlives the call.

- [ ] **Step 4: Run** `python -m pytest -q tests/test_llm_hedging.py tests/test_llm_chain.py` → all pass.

- [ ] **Step 5: Commit** — `git commit -m "feat: a slow provider in the chain is hedged with the next, and the first answer wins"`

---

### Task 6: Whole-suite gate and the measurement in production

**Files:** none new.

- [ ] **Step 1: Full suite** — from `backend/`: `CI=true python -m pytest -q --ignore=tests/e2e -n 2 --dist loadfile --cov` → all pass, `Required test coverage of 88.0% reached`.
- [ ] **Step 2: End-to-end** — `python -m pytest -q tests/e2e` → 54 passed.
- [ ] **Step 3: Lint and audit** — `ruff check .` → `All checks passed!`; `pip-audit -r requirements.txt -r requirements-dev.txt --require-hashes` → `No known vulnerabilities found`.
- [ ] **Step 4: Ask the owner to push** (a push deploys). After the deploy, the owner drafts the long Legally description in Test Studio.
- [ ] **Step 5: Read the evidence** (needs `aws login`): `docker compose logs --since 30m api | grep "llm call"` over SSM, and `GET /api/system` signed in. Record per provider: latency, reasoning tokens, answer tokens, finish reason. Expected: Studio answers marked "AI", no `finish=length`, `reasoning` well under `answer + 1024`. Put the numbers in `AUDIT.md` §0; they set plan 2's per-provider limits.
