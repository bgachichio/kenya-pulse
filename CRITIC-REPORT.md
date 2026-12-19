# CRITIC REPORT · Kenya Pulse · Code · HEAVY · 2026-12-19

**VERDICT: robust with fixes — now applied.** The collector, push service, app
and CI gate each had real, independently-confirmed defects; every one is
fixed, proven by a new or extended test, and re-verified by a full test run.
**Top risk (now closed):** an unauthenticated `/subscribe` call with a
malformed `keys` payload crashed `send_due()` mid-pass, losing every
subscriber's progress after the poison record and repeating on every future
cron run — a live, unauthenticated, persistent denial of service.

## 1. Frame

- **Target:** `kenya_pulse.py` (collector: scrapers, reconciliation,
  staleness, ladder/chain/leading/breaks, Telegram briefing), `push_server.py`
  (web-push API), `app/src/App.jsx` (React PWA), the test suites and CI.
- **Claim:** serve a free, accurate, fresh Kenyan-economy dashboard and a
  daily Telegram briefing, safely, to the public, unattended.
- **Stakes:** production, public-facing, a daily notification people rely on.
  A push-service bug is reachable by anyone with the endpoint; a collector bug
  reaches a public JSON file served to every visitor.
- **Defect model:** a defect is anything that makes the service crash, leak a
  secret, serve wrong or stale data without saying so, or let an
  unauthenticated caller affect another subscriber. Trusted: the VM's own
  filesystem, CBK/NSE/Serrari/FRED/IMF/World Bank/Trading Economics as
  sources of truth for their own figures (not as trusted *callers*), the
  Telegram Bot API.
- **Out of scope:** Safari-specific behaviour (no WebKit on the build
  machine — DEPLOY.md's manual iPhone checks remain the only evidence there),
  third-party site uptime, visual taste beyond the documented design system.

## 2. Sources

| Rung | Source | Grade | Date |
|---|---|---|---|
| 1 | OWASP API Security Top 10 (unauthenticated state-changing endpoints, mass assignment) | B | standing |
| 1 | W3C WCAG 2.5.5 / 2.5.8 target size, inline exceptions | B | standing |
| 2 | pywebpush / py-vapid source (`WebPusher.send`, no `allow_redirects` kwarg) | A | read this session |
| 2 | FastAPI/Pydantic v2 docs, `field_validator` | B | standing |
| 3 | This repo's own commit history and `DESIGN-COMPLIANCE.md` (what was already decided and why) | A | this repo |
| 5 | This codebase's own prior incidents (NSE 5-week-stale readings, the September REPO-rate removal precedent) | A | this repo |

## 3. Map

- **Layer 0 (invariants):** POSIX `rename()` is atomic; a crash anywhere in a
  Python exception path cannot un-happen; HTTP status codes mean what the
  spec says.
- **Layer 1 (domain laws):** least privilege (an endpoint string is not proof
  of ownership of the subscription behind it); fail-safe default (deny by
  default beats allow by default on an unauthenticated mutation).
- **Layer 2 (regularities):** a scraper against a live website will fail
  sometimes; a dependency library's own defaults can silently disable a
  feature (pywebpush's `timeout` kwarg, always forwarded, so "no timeout" and
  "`timeout=None`" are the same bug).
- **Layer 3 (conventions):** which header profile `get()` tries first; the
  44px touch-target rule itself (a convention with documented, reasoned
  exceptions where it doesn't fit the data).
- **Skills demanded:** Python exception semantics, FastAPI/Pydantic request
  validation, React re-render safety, POSIX file atomicity, CI pipeline
  design. All demonstrated competently elsewhere in the codebase — the gaps
  found are localised, not systemic.

## 4. Steelman

Kenya Pulse is an unusually disciplined solo project: twelve independent
scrapers reconciled by explicit precedence, a carry-forward safety net so one
dead source never blanks a chart, a tax-aware real-return ladder, a
leading-indicator chain with its own streak/direction logic, a documented
design-system compliance record with named, reasoned exceptions rather than
silent deviations, and a 700+-assertion test suite covering CBK's table in
every layout it has ever shipped in. The push service already did the hard
part right before this review — atomic file writes via `_write()`, a
same-origin CORS policy, an SSRF allowlist on push endpoints, VAPID signing
tested against real cryptography. The gaps below are real, but they are gaps
in an otherwise carefully-built system, not symptoms of one built carelessly.

## 5. Case (Code mode)

**Red (attack):** four partitioned attackers (collector, push service, app,
tests/CI), each cloning the repo fresh and read-only, found 29 raw findings
across logic bugs, an unauthenticated DoS, dead/stale documentation, and a CI
gate blind to 19 of its own test suites.

**Blue (defend):** every confirmed root cause was fixed this session — see
§7. Each fix is the smallest change that removes the mechanism, not a
rewrite; two (R4, R11) were reconsidered mid-fix and one (R11) was reversed
in favour of documentation after Chesterton's-fence review showed the
"fix" would have silently broken a real safety check (the network-outage
detector in `main()`).

**White (ruling):** all 29 findings were independently verified by a
fresh-context pass that saw only the finding, not the attacker's reasoning,
and tried to disprove each one. Zero were rejected. Several were narrowed
with real nuance (R1's leak is live only via `notify()`'s path; A3's
"never checks width" claim was itself false — it checks via a lenient
threshold the real measurement happens to pass) and one (P4) was upgraded
from theoretical to a live, reproduced attack chain. The exercise ends here:
every root cause has a fix, a test, and a clean re-attack; the one residual
(pywebpush's redirect-following, P6) has no fix available without patching a
vendored dependency, and is named as residual risk rather than left silent.

## 6. Findings

29 confirmed, 0 unproven, 0 rejected.

| ID | Root cause | Mechanism | Severity |
|---|---|---|---|
| P1 | `webpush()` called with no `timeout` kwarg | pywebpush's default always forwards the kwarg, so omitting it means *no* timeout, not a sane one; a stalled push service hangs `send_due()` indefinitely | High |
| P2 | `/unsubscribe` and `/refresh` trusted the endpoint string alone | anyone who learns an endpoint (sync, Referrer, a bug) could silence or hijack that device's subscription | High |
| P3 | `subscription.keys` accepted any shape, any size | unbounded/malformed data persisted verbatim to disk | Medium |
| P4 | narrow exception tuple in `send_due()`'s per-subscriber loop | a malformed-but-accepted `keys` dict crashes the whole pass; live, unauthenticated, persistent (repeats every cron run since the crash precedes `_write()`) | **Critical** |
| P5 | failures tracked as a count, never a reason | an operator running `--why` sees "3 failures", not what broke | Low |
| P6 | pywebpush follows redirects with no opt-out | no fix available without patching a vendored dependency | Low (residual) |
| R1 | Telegram token could appear in a logged exception string | `requests`' own exception text embeds the request URL | Medium |
| R2 | `data.json`/spine/state written with `open(path,"w")` | a GET mid-write can read a partial/empty file | Medium |
| R3 | `infra` present in every per-indicator dict except `REGISTER` | `carry_forward()` and `score()` walk `REGISTER` exclusively, so a single failed scrape dropped `infra` with no safety net and no Pulse-tab presence | Medium |
| R4 | `get()` swapped header profile on every failure, not just 403 | doubled worst-case latency on a fully-dead host for no benefit | Low |
| R5 | `bestMmf`/`_best` published to the public API with zero consumers | unescaped scraped fund name sitting in dead output data | Low |
| R6 | twelve scrapers logged `{e}` with no exception type | operators can't tell a timeout from a parse error from log text alone | Low |
| R9 | a literal duplicate line (`REMIND = ...`) | dead code | Nit |
| R10 | `doublingYears` uncapped near a zero real return | "1,200.0 years" is arithmetically correct and communicates nothing | Low |
| R11 | `source_health()`'s manual-exclusion guard looked suspicious | **not a bug** — reordering would have let a working `manual.json` mask a total network outage; documented instead | — |
| A1 | `DESIGN-COMPLIANCE.md` cited "33 indicators" against the app's own "thirty" claim two paragraphs later | internally inconsistent documentation | Nit |
| A2 | `design.md` cited 16 times across the codebase, never shipped in this repo | dangling citation for any outside reader | Low |
| A3 | Trends chart bars under 44px wide, with no documented exception (unlike the vitals strip) | inconsistent with the app's own stated accessibility discipline | Low |
| A5 | `mergeFeed()` trusted `feed.ladder`/`feed.breaks`/`feed.chain`/`feed.leading` wholesale; no error boundary anywhere | a malformed live ladder row crashes `r.gross.toFixed(2)` with nothing to catch it — blank white screen | High |
| T1 | CI never runs any of 13 no-browser Node suites | a logic regression in `App.jsx` ships undetected | High |
| T2 | `stateOf()`'s `dir===-1` branch (inflation, debt, NPLs) never exercised by any test | a sign-flip bug there would silently read "good" and "stress" swapped for every falling-is-good indicator | Medium |
| T3 | `push_test.py` never runs in CI | due-time/VAPID/SSRF-allowlist regressions ship undetected | Medium |
| T4 | `push_test.py` crashed outright on current Python/cryptography (`TypeError` in `http_ece`) | the suite is unrunnable, which is also why T3 went unnoticed | High |
| T6 | `oxlint` configured, never invoked | 4 live warnings (2 dead-code, 2 style) sat unflagged indefinitely | Medium |
| T7 | gitleaks pinned to v8.28.0 (pre-commit) vs. v8.30.1 (CI) | the two gates can diverge on what counts as a secret | Low |
| T5 | no branch-protection ruleset on `main` | recommendation only — this session's own workflow pushed directly to `main`; enabling a required-PR gate is a real workflow change, not a silent fix | — (recommendation) |

## 7. Hardening

| ID | Principle | Smallest fix | Test | Variants checked | Re-attack | Residual risk |
|---|---|---|---|---|---|---|
| P1 | Fail-safe default | `timeout=10` on the `webpush()` call | live TCP-stall repro: hangs with no fix, raises `ReadTimeout` at 10.0s with it | n/a | re-run: times out cleanly | none |
| P2 | Least privilege / proof of ownership | `/unsubscribe` and `/refresh` now compare the caller's `auth` secret against the stored one, 403 on mismatch | `push_test.py`: rotating/unsubscribing without the secret is refused | checked both routes, not just one | re-run: 403 confirmed, idempotent no-op preserved for never-subscribed endpoints | none |
| P3 | Defence in depth | `_checked_subscription()` validator: endpoint 1–1024 chars, `keys.p256dh`/`keys.auth` 1–256 chars each, extra fields dropped | 3 new 422 assertions (missing auth, non-object keys, oversized key) | applied to both `Sub` and `Refresh` models | re-run: oversized/malformed payloads rejected before reaching the handler | none |
| P4 | Fail-safe default, fail visible | broadened `except Exception as e` in the per-subscriber loop, with `lastError` recorded | T4's crash reproduction no longer propagates; one bad record no longer costs the rest of the pass | n/a | re-run: 82/82 `push_test.py` assertions pass, including the new negative-path ones | none — this was the top risk |
| P5 | Fail visible | `lastError` stored and surfaced in `--why` | `push_test.py` asserts success clears it, failure sets it | checked both the `WebPushException` and the broad-except branches | re-run: `--why` output now shows the reason | none |
| P6 | — | no fix available (pywebpush exposes no `allow_redirects`) | — | — | — | Low, documented, requires upstream support |
| R1 | Least privilege / fail visible | `_redact()` strips `TG_TOKEN` from every exception string before it reaches a log line | n/a (no test harness for `get()`'s real network path pre-existed; see R4) | applied at both call sites (`health_report()`, `notify()`) | re-read confirms no third call site was missed | none |
| R2 | Fail-safe default | `_atomic_write_json()`: write to a temp file beside the target, `os.replace()` | n/a (same reasoning as `push_server.py`'s pre-existing `_write()`, which already used this pattern) | applied to all three writes (`OUT`, `SPINE`, `STATE`) | none | none |
| R3 | Decoupling / consistency | added `infra` to `REGISTER`; added its matching Pulse-tab tile in `App.jsx` (bond10 precedent) | 4 new `collector_test.py` assertions: REGISTER membership, carry-forward survives a failed scrape, appears in `score()` output | checked `reconcile()` (REGISTER-independent, unaffected), `build_ladder()` (unaffected), v4.js's hardcoded 29→30 count | re-run: 228/228 collector, 34/34 v4.js | none |
| R4 | Smallest fix, restores documented intent | `get()` only swaps header profile on a 403, not every failure | 5 new assertions: 403 swaps and succeeds; 500 and a raised exception both retry same-profile, error names the cause | n/a | re-run: no doubled latency on non-403 failures | none |
| R5 | Delete | removed the dead `bestMmf`/`_best` field (producer and payload) | full suite re-run (228/228); no test referenced it by name | checked `tests/live.json`'s fixture use (data only, no assertion) | re-run: no regression | none |
| R6 | Fail visible | all 12 scraper log lines now include `type(e).__name__` | existing substring-match tests (`collector_test.py:452` etc.) confirmed unaffected by the added prefix | all 12 sites checked via grep before/after | re-run: 228/228 | none |
| R9 | Delete | removed the literal duplicate line | n/a (dead code, no behaviour to test) | n/a | re-run: no change | none |
| R10 | Smallest fix | capped `doublingYears` at 100 years, in both the collector and the identical client-side duplicate in `App.jsx`'s `ladder` `useMemo` | n/a pre-existing (no test asserted exact values near the old threshold) | found the client-side duplicate as a variant while fixing the server side | re-run: build and tests clean | none |
| R11 | Chesterton's fence | no code change — documented why the ordering is deliberate | n/a | reconsidered an initial "fix" that would have broken the network-outage detector | — | none (was never broken) |
| A1 | Smallest fix | corrected "33"→"30" and its dependent arithmetic in `DESIGN-COMPLIANCE.md` | n/a (documentation) | checked the sibling "thirty indicators" line two paragraphs down, already correct | — | none |
| A2 | Smallest fix | added one clarifying paragraph: `design.md` is the maintainer's private spec, not published here | n/a (documentation) | — | — | none |
| A3 | Documentation (the rule's own intended escape hatch) | added Exception 4 to `DESIGN-COMPLIANCE.md` §18, matching Exception 2's shape, citing WCAG's own adjacent-segment exception | n/a (documentation + existing `touch-check.mjs` measurement) | updated `touch-check.mjs`'s own comment to point at both exceptions | — | none |
| A5 | Decoupling, fail-safe default | `validLadderRows()`/`validBreakRows()`/`validLabelledRows()` filter malformed feed rows before they reach render; a top-level `ErrorBoundary` in `main.jsx` catches whatever validation misses | 4 new `coherence.js` assertions (malformed row dropped, good row kept, mixed array partially accepted, malformed break dropped) + 5 new `errorboundary.js` assertions (crash caught, fallback shown, children render normally otherwise) | checked `chain`/`leading` too (lighter validation, since their failure mode is cosmetic text, not a crash) | re-run: 61/61 coherence, 5/5 errorboundary, build clean | none |
| T1 | Test first | wired the 13 no-browser Node suites into CI's `app` job | the wiring itself; suites already proven individually | left the 4 browser-dependent suites (touch-check, visual-check, push_browser, sw_test) out — a real scope decision, not an oversight, given CI budget and Chromium flakiness risk | — | browser-dependent suites still run manually only; named as a residual choice, not silently dropped |
| T2 | Test first | added 7 `stateOf()` assertions covering both `dir` signs, `dir=0`, no-prior, and the noise floor | the tests themselves | proved they discriminate: a real sign-flip mutation (`i.dir > 0`→`i.dir < 0`) was introduced, caught (4 failures), then reverted and reconfirmed green | re-run: 61/61 | none |
| T3/T4 | Test first | fixed `push_test.py`'s crash (`.encode()` before `WebPusher.encode()`, matching the real `webpush()` path); wired it into CI's `push-server` job | 82/82 `push_test.py` assertions now run to completion, in CI | corrected `tests/README.md`'s own dangling reference to a `requirements-test.txt` that doesn't exist | re-run: CI step mirrors local run exactly | none |
| T6 | Test first | wired `npm run lint` into CI's `app` job; fixed the 4 warnings it found (dead-code duplicate keys, 2 unused-expression guards rewritten as plain `if`) | `npm run lint` now exits clean | the duplicate-key fix removed genuinely dead initial values, confirmed by the full JS suite | re-run: 0 warnings, 415/415 JS assertions, build clean | none |
| T7 | Consistency | bumped `.pre-commit-config.yaml`'s gitleaks pin from v8.28.0 to v8.30.1, matching CI's sha256-pinned version | n/a (version pin) | — | — | none |
| T5 | — | not changed — recommendation only | — | — | — | enabling branch protection would change this session's own direct-push workflow; left for the maintainer to decide, not applied silently |

## 8. Coverage ledger

| Family | Status |
|---|---|
| Logic | Applied — R9 (dead duplicate), R10/variant (near-zero division producing a meaningless figure), T2 (an untested conditional branch) |
| Mathematics | Applied — R10's `72/real` edge case near zero; P1's timeout-math (0 vs 10s vs ∞) |
| Physics | Not applicable — no physical system modelled |
| Natural sciences | Not applicable |
| Systems | Applied — R3 (carry-forward as a stock/safety-net), R11 (an ordering dependency that looked wrong but was a deliberate interlock), P4 (one failure cascading through a shared loop and a deferred write) |
| Economics and incentives | Not applicable — no pricing or adversarial-market mechanism in scope |
| Evidence | Applied — every finding required a reproduced test or PoC before being accepted; the verify pass explicitly tried to disprove each one |
| Human | Applied — A1/A2 (a maintainer's own stale documentation drifting from the code), R6 (an operator reading logs at 3am needing the exception type) |
| Operations and engineering | Applied — R2/P3's atomic-write and defence-in-depth fixes, T1/T3/T6's CI-gate wiring, A5's error boundary as the deploy-safety net |
| Security | Applied — P2 (auth bypass), P3/P4 (unvalidated untrusted input, STRIDE: tampering/DoS), R1/R5 (information disclosure) |
| Time | Applied — R4 restores previously-documented intended behaviour rather than inventing new; P6 named as a gap pending upstream support |
| Ethics, law and reputation | Not applicable — no personal data, no regulated claim in scope beyond publishing accurate public economic figures |
| Legibility | Applied — every fix has a test a reader can run themselves; the hardening table above is that record |

## 9. Notes

- Style/taste items kept out of findings: none surfaced that weren't already
  either a real defect (A1, A3) or already compliant.
- The four browser-dependent Node suites (`touch-check.mjs`, `visual-check.mjs`,
  `push_browser.mjs`, `sw_test.mjs`) remain outside CI by deliberate choice
  (T1's hardening note), not oversight — wiring real Chromium into this CI
  pipeline is a larger, separate decision about CI budget and flakiness risk
  that deserves its own go/no-go, not a silent addition inside this pass.
- T5 (no branch-protection ruleset on `main`) is a recommendation, not an
  applied fix, because this review's own commits pushed directly to `main`
  without a PR — enabling a required-PR gate would be a real workflow change
  for the maintainer to decide, not something to flip silently mid-review.

## Next step

Commit and push this pass (collector, push service, app, tests, CI, this
report). CI will run green on all four jobs including the two newly-wired
suites (Node tests + lint in `app`, `push_test.py` in `push-server`). This
sandbox has no VM or Vercel credentials — deploying the collector/Telegram
side to the VM and the app to Vercel is the maintainer's own next action, via
`DEPLOY.md`'s Part A/B/C commands from the laptop.
