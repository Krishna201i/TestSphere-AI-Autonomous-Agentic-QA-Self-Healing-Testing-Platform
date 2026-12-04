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
product has one user today; the design must stay right when it has many, so a long
run takes turns with other queued runs instead of holding the worker.

## Goals

- Every page type of the site is found and covered: every reachable same-site page,
  every form, every link, every flow, at any depth.
- AI work (planning, drafting, analysing failures, suggesting flows) is complete:
  no answer is cut off by a token limit or abandoned by a time budget.
- Work is split into small **units**, run side by side where the resource allows:
  AI units across the providers, browser units across tabs of one browser.
- Nothing is skipped silently. A unit that fails after its retries is listed in the
  report by name with the reason in words, and its siblings' results are kept.
- A run interrupted by a deploy or a crash resumes from its last finished unit, and
  its report is the same as if it had never been interrupted (proven in CI).
- A long run never blocks other runs: it takes turns through the existing fair queue.

## Non-goals

- More machines, a bigger instance, or new infrastructure (Redis, Celery, Ray).
  Production stays one EC2 t3.small (2 GB + 2 GB swap) running api, worker, caddy
  and sandbox-gate.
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
- **Page types: URL pattern and page structure together.** A URL alone cannot tell
  page types apart: `/p?id=1` and `/p?id=2` may be a product and a checkout. Each
  page gets two keys:
  - its **URL pattern**: id-like path segments and query values (numbers, UUIDs,
    hashes, slugs that vary among siblings) replaced by a placeholder, so
    `/product/17` and `/product/18` share `/product/{id}`;
  - its **structure fingerprint**: a similarity hash (SimHash) of the page's element
    skeleton (tag names, ARIA roles and landmarks, form and input kinds, nesting),
    ignoring text, ids, classes with digits, and repeated list items.

  Two pages are the same type only when their URL patterns match **and** their
  fingerprints are near (Hamming distance within a threshold). A shared pattern with
  a different structure is a different type. Distinct patterns are always distinct
  types: structure never merges `/about` into `/careers`, whose content differs.
  Each type is covered on 2 samples; the report lists every URL of each type.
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

### 5. Checkpoints, resume, and proving it

Each finished unit's result is saved as it completes (batched to bound Firestore
writes), in a sub-collection of the run. Resuming is the riskiest part of this
design, so three rules make it safe and a test proves it:

- **Idempotency keys.** Every unit has a key: a hash of the run id, the stage, the
  unit kind and its inputs. A unit whose key has a saved result is not run again.
  Every side effect a unit makes (a test case, an execution, a finding, a healed
  locator) is written get-or-create by that key, so repeating a half-finished unit
  cannot create a duplicate.
- **No state outside the checkpoints.** A unit's inputs come only from saved results
  of earlier units, never from memory left in the process, so a resumed run computes
  exactly what an uninterrupted one would.
- **Resume, not interrupted.** On start, a run with saved units continues from them;
  a run whose worker died goes back into the queue as resumable instead of being
  marked interrupted.

**The proof (a CI test).** A pipeline run against the fixture site is killed at
random points (between units and inside one, several seeds), then resumed until it
finishes. Its report must equal the report of an uninterrupted run (timestamps and
durations aside), and the database must hold no duplicate test cases, executions or
findings. Any difference fails the test.

### 6. Taking turns

A run does not hold the worker until it finishes. Between units, after a time slice
of working time (5 minutes, configurable), it checks whether another run is queued.
If one is, it saves its place, goes back into the queue as resumable, and the
existing fair claim (round-robin by owner) decides what runs next. With one user and
nothing else queued it never yields, so it costs nothing today. A run paused for the
AI quota also leaves the worker free meanwhile.

### 7. When the AI quota runs out: pause, never skip

The per-run token budget (`LLM_MAX_TOKENS_PER_RUN`) goes: it is a cap. When every
provider in the chain reports its quota used up (a daily or zero limit), the run
saves its place and **pauses** with the stage line saying so and when it expects to
continue (the soonest quota reset the providers report, else the next UTC day). The
worker checks again at that time and the run resumes from its checkpoints. Nothing
falls back to the rules to save time. A paid key added later simply makes pauses
rare.

### 8. A safety stop, not a time budget

A run has no time budget. One guard against a runaway: a hard stop at 6 hours of
*working* time (configurable; time paused for a quota does not count) that ends the
run as **incomplete**, listing every unit not done.
It should never fire on a real site; when it does, the report says what was left.

### 9. The report

The report adds a coverage section: page types found, units done, units that failed
(each with why), and anything a trap rule stopped. "Done" means every unit was
attempted.

## Decided by the owner

- Full coverage over speed; 15–20 minute background runs are acceptable.
- Long runs take turns through the fair queue, so the design holds with many users.
- Approach A.
- Page types by URL pattern and structure fingerprint together.
- Resume proven by a crash-injection CI test, with idempotency keys on every unit.
- When the AI quota runs out mid-run, the run pauses and resumes after the reset;
  the per-run token budget goes.

## Calls made in this design (the owner may change them)

- "Everything" means every page **type**, 2 samples each, every URL listed.
- A 5-minute time slice before a run yields to another queued run.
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
- The id-segment rules, the fingerprint's skeleton features and its distance
  threshold (tuned on real sites so the generation gate does not drop), and the trap
  rule's thresholds.
- The kill points and seeds of the crash-injection test.
- Per-provider limits from each free tier's published quotas.
- Batching of checkpoint writes.
- The order of the work; each step ships behind the existing tests plus its own.
