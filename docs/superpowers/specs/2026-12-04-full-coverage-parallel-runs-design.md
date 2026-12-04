# Full-coverage runs through parallel units — design

Status: for approval, 2026-12-04

## Why

TestSphere cuts its own work short to finish quickly: 5 AI tests per run, 3 linked
and 5 routed pages, 2 forms per page, 15 link clicks, 8 flow suggestions, a 15-step
explorer, 120 s for an AI draft. Each cap was reasonable alone; together they make a
run's results thinner than the app deserves, and a long Test Studio description
failed outright (cut off, then timed out).

The owner's rule: **a run covers everything, in full, and skips nothing to save
time.** A run may take 15–20 minutes (longer for a big site) in the background. The
product has one user, so a long run holding the worker is acceptable.

## Goals

- Every page type of the site is found and covered: every reachable same-site page,
  every form, every link, every flow, at any depth.
- AI work (planning, drafting, analysing failures, suggesting flows) is complete:
  no answer is cut off by a token limit or abandoned by a time budget.
- Work is split into small **units**, run side by side where the resource allows:
  AI units across the providers, browser units across tabs of one browser.
- Nothing is skipped silently. A unit that fails after its retries is listed in the
  report by name with the reason in words, and its siblings' results are kept.
- A run interrupted by a deploy or a crash resumes from its last finished unit.

## Non-goals

- More machines, a bigger instance, or new infrastructure (Redis, Celery, Ray).
  Production stays one EC2 t3.small (2 GB + 2 GB swap) running api, worker, caddy
  and sandbox-gate.
- Fairness between users: one user (revisit if that changes).
- Frontend changes. Progress already shows as stage detail lines ("12 of 40 run");
  any new screen waits for the owner's design.

## Anti-goals (a failure even if it works)

- Skipping work quietly, or ending a run "done" with parts never attempted.
- Testing 10,000 product pages one by one: hours of browser time that find nothing
  a few samples would not.
- Hitting the AI providers' rate limits harder and failing more often than today.
- A run that can never end (a crawler trap, an endless calendar).

## Constraints

- One worker process on 2 GB; one Chromium. Its memory decides how many tabs run at
  once (today 1: `ENGINE_MAX_BROWSERS` = `PIPELINE_TEST_CONCURRENCY` = 1).
- AI providers are free tiers behind the fallback chain (Gemini, NVIDIA Nemotron,
  NVIDIA Gemma, Groq): requests per minute and tokens per minute are the limit on
  parallel AI work, not CPU.
- All four models think before they answer; thinking tokens are believed to count
  against `max_tokens` (OpenAI's schema says so; Gemini's and Groq's docs are not
  explicit) and take time.
- Firestore free tier: 50,000 reads and 20,000 writes a day.
- Pull-based CD restarts the containers within 2 minutes of every push.
- The pipeline keeps its stage structure (codebase, analyze, plan, execute,
  acceptance, security, unit, fix, suite) and its 2,200+ tests.

## Approaches considered

- **A. Parallel units inside the existing worker (chosen).** The run is a list of
  small units with plain inputs and outputs; AI units run concurrently under
  per-provider limits; browser units share the run's one browser as separate tabs;
  each finished unit is saved. No new infrastructure, fits one machine.
- **B. A distributed task queue in the database.** Each unit a record any worker on
  any machine claims. Real cross-machine scale, but nothing gained on one machine,
  many more Firestore reads, and harder ordered merging. A's units are designed to
  move onto such a queue unchanged if machines are ever added.
- **C. Celery + Redis or Ray.** Proven, but new services on a full 2 GB server for
  one user.

The owner chose A.

## Design

### 1. The AI layer first (every AI unit depends on it)

1. **Measure.** One structured log line per model call: provider, model, latency,
   prompt / reasoning / answer tokens, finish reason, outcome. Per-provider success
   rate and latency (rolling) in the admin system status.
2. **Control thinking.** A request states how much reasoning it needs; structured
   answers (steps, plans, flows) ask for low. The provider sends each model its own
   parameter (Gemini and gpt-oss: `reasoning_effort`; Nemotron: thinking off, as
   now) and adds the thinking allowance on top of the answer's `max_tokens`, so the
   answer always has its full room.
3. **Deadlines flow down.** A caller's deadline is carried (context variable) through
   the session's retries, the chain and each HTTP call: no layer waits past it, and
   no retry starts that cannot finish.
4. **Hedging.** When the chain's current provider has not answered within its usual
   latency (its measured p90, bounded), the next provider is asked too; the first
   valid answer wins and the other request is cancelled. Benching stays.
5. **Per-provider concurrency limits.** Parallel units share a limit per provider
   (configurable, from its free tier's requests and tokens per minute), so fan-out
   queues instead of drawing 429s.

### 2. Units

A unit is one piece of work with plain JSON inputs and a plain JSON result: discover
a page, analyse a page, check a form, follow a link, plan a page's tests, draft a
Studio part, run a test, analyse a failure, scan a page. Each has its own deadline
(sized for the work, not for the run) and a bounded retry. A unit that still fails
produces a **failure result** (what, why in words), never an exception that ends its
stage.

A stage runs its units through one of two pools:
- **AI pool:** unbounded fan-out, throttled by the per-provider limits above.
- **Browser pool:** N tabs of the run's shared browser, N measured on the server
  (target 2–3; stays 1 if memory says so).

Results merge in a fixed order (the order units were created), so reports do not
change with timing.

### 3. Full discovery

Discovery becomes a breadth-first crawl of same-site pages from the start page and
the code routes, at any depth, until no new page is found:
- **Page types.** URLs that differ only in an id-like path segment or query value
  (`/product/17`, `/product/18`) are one page type; each type is covered on 2
  samples. Distinct paths are always distinct types.
- **Traps.** A crawl stops following a path pattern that keeps producing new URLs
  without new page types (calendars, infinite pagination) and reports it.
- Robots rules and the egress guard apply as today; sign-in-first sessions crawl
  the signed-in site.

### 4. The time-saving caps go

| Cap today | Becomes |
|---|---|
| `max_ai_tests` 5 (≤20) | every test the planner proposes for every page type |
| link pages 3, route pages 5 | every page type the crawl finds |
| forms per page 2 | every form |
| link clicks 15 | every distinct link target |
| flow suggestions 8 | every flow the routes and pages support |
| explorer 15 steps / 240 s | a per-step deadline; steps until the goal is met or proven unreachable (bounded by a no-progress rule) |
| AI draft 120 s total | per-unit deadlines; long inputs in parts (as Studio does now) |
| security pages 5 | every page type |

Caps that guard safety or memory stay (body sizes, repository size, prompt element
lists, list endpoint pages).

### 5. Checkpoints and resume

Each finished unit's result is saved on the run as it completes (batched to bound
Firestore writes). On start, a run whose saved units exist continues from them
instead of being marked interrupted; units are idempotent (a test case is created
once, keyed by its plan). The worker takes no new run while one is resumable.

### 6. When the AI quota runs out: pause, never skip

The per-run token budget (`LLM_MAX_TOKENS_PER_RUN`) goes: it is a cap. When every
provider in the chain reports its quota used up (a daily or zero limit), the run
saves its place and **pauses** with the stage line saying so and when it expects to
continue (the soonest quota reset the providers report, else the next UTC day). The
worker checks again at that time and the run resumes from its checkpoints. Nothing
falls back to the rules to save time. A paid key added later simply makes pauses
rare.

### 7. A safety stop, not a time budget

A run has no time budget. One guard against a runaway: a hard stop at 6 hours of
*working* time (configurable; time paused for a quota does not count) that ends the
run as **incomplete**, listing every unit not done.
It should never fire on a real site; when it does, the report says what was left.

### 8. The report

The report adds a coverage section: page types found, units done, units that failed
(each with why), and anything a trap rule stopped. "Done" means every unit was
attempted.

## Decided by the owner

- Full coverage over speed; 15–20 minute background runs are acceptable.
- One user: a long run may hold the worker until it finishes.
- Approach A.
- When the AI quota runs out mid-run, the run pauses and resumes after the reset;
  the per-run token budget goes.

## Calls made in this design (the owner may change them)

- "Everything" means every page **type**, 2 samples each.
- Interrupted runs resume from their last saved unit.
- A 6-hour safety stop that reports the run incomplete.
- Low reasoning for structured answers.
- The AI layer is fixed before any cap is lifted.
- Unit results are saved in a sub-collection of the run, not on its document
  (Firestore's 1 MB document limit).
- Hedging asks at most one extra provider per call, and only past the current
  provider's usual latency (it spends tokens twice).
- Test Studio's 2,000-character description limit goes too: long descriptions are
  drafted in parts.

## Left to the builder

- Measuring tab memory on the instance and choosing N.
- The id-segment heuristic for page types, and the trap rule's thresholds.
- Per-provider limits from each free tier's published quotas.
- Batching of checkpoint writes.
- The order of the work; each step ships behind the existing tests plus its own.
