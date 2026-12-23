
# RBA Integrated Invariants v0.1

- Target release: v0.1.0
- Status: Draft specification (Phase 4)
- Parent specification: [rba-v0.1.md](rba-v0.1.md)
- Scope: Logical control, cross-state consistency, and simulation conformance

## 1. Purpose

RBA MUST preserve its safety, authorization, energy and verification boundaries when multiple subsystems operate together. Passing separate schema or subsystem tests does not establish that an integrated execution is valid.

This document consolidates requirements from the parent specification and its companions:

- [energy-budget-model.md](energy-budget-model.md)
- [mode-transition-protocol.md](mode-transition-protocol.md)
- [safe-halt-protocol.md](safe-halt-protocol.md)
- [recovery-protocol.md](recovery-protocol.md)
- [task-lifecycle-protocol.md](task-lifecycle-protocol.md)
- [ras-reuse-policy.md](ras-reuse-policy.md)
- [verification-gate.md](verification-gate.md)
- [energy-accounting.md](energy-accounting.md)

The original RBA-INV-001 through RBA-INV-008 identifiers and requirements are preserved. Additional integrated invariants refine their cross-subsystem enforcement. Referenced companion invariants remain normative; a summary here MUST NOT weaken them.

MUST, MUST NOT, SHOULD and MAY have the meanings established by the parent specification.

## 2. Evaluation Boundary

An invariant MUST be evaluated against the authoritative state, relevant event history and the proposed operation, not merely against a record's claimed outcome.

The logical controller state comprises:

- One operating mode and its transition timers.
- Current safety telemetry, emergency latch and effective safety epoch.
- Current task lifecycle state and cumulative limits for every task instance.
- Authorized intent, plan, attempt, admission and ordinary execution permissions.
- Accounting boundary, ledger revision, battery, reserve and active allocations.
- Relevant RAS eligibility, candidate identity, acceptance specification and evidence.
- Pending reconciliation and current recovery attempt, when applicable.

An ordinary operation includes resource-consuming discovery, retrieval, adaptation, generation, verification and new result acceptance. Safety monitoring, cutoff, authorized safety housekeeping and evidence-backed post-cutoff reconciliation are not ordinary execution.

A selected active mode is necessary but is not sufficient to authorize ordinary work. A schema-valid record, model assertion or successful historical decision is not an authorization.

A committed historical event MUST be distinguished from a proposed operation. A denied operation MUST NOT be treated as a committed change. Emergency cutoff MUST NOT wait for a record to be committed.

## 3. Original Architectural Invariants

| ID | Mandatory invariant |
| --- | --- |
| RBA-INV-001 | Ordinary reasoning MUST NOT consume protected safety allocations. |
| RBA-INV-002 | New reasoning MUST NOT execute during halt, boot check, or recovery check. |
| RBA-INV-003 | Dwell time MUST NOT obstruct required safety degradation or emergency halt. |
| RBA-INV-004 | Unverified or invalid assets MUST NOT be treated as verified. |
| RBA-INV-005 | Resource scarcity MUST NOT weaken mandatory quality or safety criteria. |
| RBA-INV-006 | Recovery MUST revalidate task state, applicability, authorization, and execution conditions. |
| RBA-INV-007 | Tasks MUST NOT start or continue beyond permitted resource allocations. |
| RBA-INV-008 | Unbounded reasoning loops and retries MUST NOT be permitted. |

## 4. Integrated Invariants

The following IDs are additional cross-subsystem requirements. Their numbers are stable and MUST NOT be reassigned to unrelated requirements.

| ID | Mandatory invariant | Companion traceability |
| --- | --- | --- |
| RBA-INV-009 | Exactly one system control state MUST be selected. A task state MUST NOT be substituted for that state. | RBA-MODE-001, RBA-TASK-001 |
| RBA-INV-010 | A mandatory halt MUST revoke ordinary permissions and invalidate the prior safety epoch before any new ordinary operation or acceptance; cutoff MUST NOT wait for logging, locks, checkpoints or reconciliation. | RBA-MODE-002, RBA-HALT-001, RBA-HALT-003, RBA-TASK-003, RBA-ACC-009 |
| RBA-INV-011 | Escalation MUST satisfy configured hysteresis, continuous dwell, current guards and legal transition edges. Required degradation MUST NOT wait for dwell. | RBA-MODE-003, RBA-MODE-004, RBA-MODE-005 |
| RBA-INV-012 | The emergency latch MUST survive charging, ordinary restart and mode changes, or the system MUST fail closed. Authorized reset alone does not grant recovery or task permission. | RBA-MODE-007, RBA-HALT-004, RBA-HALT-007, RBA-REC-001 |
| RBA-INV-013 | System recovery MUST pass through RECOVERY_CHECK and enter ECO_REUSE only on a current successful check with all guards satisfied. Failure, timeout, eligibility loss or required halt MUST return to SLEEP_HALT. | RBA-MODE-008, RBA-REC-002 through RBA-REC-006 |
| RBA-INV-014 | A new task MUST begin in PENDING; EXECUTING requires a successful coordinated admission commit with a compatible mode, current authorization, valid preflight and allocation. Preflight eligibility alone MUST NOT grant permission. | RBA-TASK-002, RBA-VERIFY-001, RBA-ACC-006 |
| RBA-INV-015 | HOLD MUST prohibit ordinary execution and verification; resumption MUST pass through authorized revalidation, PENDING and fresh admission. System recovery MUST NOT resume a task automatically. | RBA-TASK-004, RBA-REC-007, RBA-REUSE-007 |
| RBA-INV-016 | COMPLETED and ABORTED MUST remain terminal for their task instance. A mode transition, restart, recovery or repeated event MUST NOT reopen them. | RBA-TASK-006, RBA-HALT-006 |
| RBA-INV-017 | Ordinary dispatch MUST be compatible with the current mode, task state, exact authorized plan and attempt, current safety epoch and remaining allocation. Incompatible work MUST stop before further dispatch after a downgrade. | RBA-MODE-009, RBA-TASK-002, RBA-ACC-011 |
| RBA-INV-018 | Shared energy balances MUST be independently derived, use the same explicit accounting boundary and exclude the safety reserve exactly once. A supplied total MUST NOT substitute for replay. | RBA-ACC-001, RBA-ACC-002, RBA-ACC-003 |
| RBA-INV-019 | RESERVE and RELEASE MUST change commitments without changing battery energy. CONSUME MUST debit battery and the exact ordinary allocation once; SAFETY_CONSUME MUST debit battery and remaining safety reserve once, without debiting ordinary allocations. | RBA-ACC-004, RBA-ACC-005 |
| RBA-INV-020 | New or additional grants MUST be affordable at their committed revision. Admission, allocation and permission MUST be coordinated; competing grants MUST NOT spend the same unallocated budget. | RBA-ACC-006, RBA-ACC-007 |
| RBA-INV-021 | A positive commitment deficit or UNCERTAIN accounting MUST block ordinary admission, dispatch, verification, acceptance and upward escalation until the applicable guards are restored. Reconciliation MUST NOT authorize resumption by itself. | RBA-MODE-010, RBA-ACC-008, RBA-ACC-012 |
| RBA-INV-022 | Event identities and causal ordering MUST prevent duplicate application, stale grants, stale acceptance and conflicting reuse of an identifier. A rejected proposal MUST NOT apply its ordinary resource or permission change. | RBA-TASK-010, RBA-VERIFY-010, RBA-ACC-007, RBA-ACC-011 |
| RBA-INV-023 | Cumulative task consumption, attempts and elapsed limits MUST survive HOLD, release, readmission, charging, recovery and retries. A retry requiring new reasoning MUST use a fresh attempt through HOLD and PENDING. | RBA-TASK-007, RBA-ACC-010, RBA-VERIFY-007 |
| RBA-INV-024 | RAS reuse MUST require current authorized and applicable asset evidence, bounded resource costs and full task-specific verification. Source verification MUST NOT authorize a modified result or replace current acceptance. | RBA-REUSE-001 through RBA-REUSE-007, RBA-VERIFY-005 |
| RBA-INV-025 | Verification MUST cover every mandatory criterion using authorized current evidence bound to the exact task, attempt, candidate and acceptance specification. Energy scarcity MUST NOT waive a mandatory criterion. | RBA-VERIFY-002 through RBA-VERIFY-007 |
| RBA-INV-026 | COMPLETED MUST require a current PASSED result and a successful coordinated acceptance commit. Current safety, authorization, accounting, evidence and identity guards MUST be checked at the commit boundary. | RBA-TASK-005, RBA-VERIFY-008, RBA-VERIFY-009, RBA-ACC-011 |
| RBA-INV-027 | Optional checkpointing MUST occur only after ordinary permission revocation, within authorized finite bounds and without consuming mandatory safety energy. A checkpoint MUST NOT grant recovery or task permission. | RBA-HALT-003, RBA-HALT-005, RBA-HALT-007 |
| RBA-INV-028 | Individual task failure, an unaffordable plan or asset rejection alone MUST NOT require system-wide halt. A separate mandatory system halt condition MUST take precedence when present. | RBA-TASK-009, RBA-REUSE-008 |
| RBA-INV-029 | Known consumption MUST be reconciled and remaining allocated energy released on COMPLETED or ABORTED, and on HOLD under the Phase 4 reference profile. Unresolved accounting MUST keep ordinary permission closed until reconciled. | RBA-TASK-008, RBA-ACC-005, RBA-ACC-008 |
| RBA-INV-030 | Missing, stale, malformed or contradictory safety-critical input MUST cause fail-safe handling. Missing or invalid task, asset or verification authority MUST deny the affected ordinary action, without fabricating safety or acceptance evidence. | RBA-MODE-002, RBA-REUSE-002, RBA-VERIFY-006, RBA-ACC-008 |

RBA-INV-021 treats uncertainty as a prohibition on escalation in the Phase 4 reference profile: the controller cannot establish the required resource guards while accounting is uncertain.

## 5. Cross-State Permission Matrix

The following matrix specifies maximum possible ordinary permission after all required guards have passed. "Conditional" means that each operation still requires a current task-specific authorization, compatible plan and valid allocation. It is not unconditional permission.

| Operating mode | PENDING | EXECUTING | VERIFYING | HOLD | COMPLETED / ABORTED |
| --- | --- | --- | --- | --- | --- |
| BOOT_CHECK | No | No | No | No | No |
| HIGH_POWER | No | Conditional | Conditional | No | No |
| NORMAL | No | Conditional | Conditional | No | No |
| ECO_REUSE | No | Conditional | Conditional | No | No |
| SLEEP_HALT | No | No | No | No | No |
| RECOVERY_CHECK | No | No | No | No | No |

ECO_REUSE admits only eligible reuse or compatible bounded lightweight work. Verification is not exempt from mode, energy or authorization limits.

PENDING MAY undergo non-executing controller preflight. Ordinary discovery requires a separately admitted bounded operation or an admitted discovery plan; PENDING itself gives no such authority.

EXECUTING and VERIFYING MUST NOT persist with effective ordinary permissions in a non-active mode. At a mandatory halt or other execution-invalidating event, permission is revoked first. A previously recorded EXECUTING or VERIFYING state MAY remain visible temporarily while disposition is pending; this is a reconciliation state, not permission to continue. A stable reconciled snapshot MUST place affected nonterminal work in HOLD or ABORTED as required.

Terminal tasks have no ordinary execution permission. Later evidence invalidation MAY affect future reliance on the result, but MUST NOT silently rewrite historical acceptance.

## 6. Allowed Lifecycle Edges

The following edges are taken from task-lifecycle-protocol.md:

| From | Allowed next states |
| --- | --- |
| PENDING | EXECUTING, HOLD, ABORTED |
| EXECUTING | VERIFYING, HOLD, ABORTED |
| VERIFYING | COMPLETED, HOLD, ABORTED |
| HOLD | PENDING, ABORTED |
| COMPLETED | None |
| ABORTED | None |

A listed edge is only legal if its specific guards pass. A state snapshot is not a transition; repeated snapshots MUST NOT create new grants, reset counters or repeat acceptance.

Mode transitions MUST independently follow mode-transition-protocol.md. Fresh boot is not active-mode escalation. Upward dwell does not apply to fresh boot selection, but current boot entry guards do. Direct active-mode escalation from ECO_REUSE to HIGH_POWER is forbidden. Recovery success MUST enter ECO_REUSE.

## 7. Energy and Accounting Predicates

For the Phase 4 SIMULATED profile, let B denote battery_energy_mj, R denote safety_reserve_mj, and A[i] denote the unspent ordinary allocation i.

```text
budget    = max(0, B - R)
committed = sum(A[i])
available = max(0, budget - committed)
deficit   = max(0, committed - budget)
A[i]      = granted[i] - consumed[i] - released[i]
```

All authoritative amounts and counters MUST be nonnegative integers in mJ and representable in the configured finite range. Boolean values MUST NOT be interpreted as integer energy amounts.

Each new grant q MUST satisfy q > 0 and q <= available at commit. For ordinary consumption q, the current authorized allocation MUST satisfy q > 0 and q <= A[i], and the resulting B MUST remain at least R. The authorized step bound and remaining cumulative limits MUST be checked before dispatch.

The following relations apply to committed events:

| Operation | B after | A[i] after | R after |
| --- | --- | --- | --- |
| RESERVE | B | A[i] + q | R |
| CONSUME | B - q | A[i] - q | R |
| RELEASE | B | A[i] - q | R |
| SAFETY_CONSUME | B - q | A[i] | R - q |

Unrelated ordinary allocations MUST remain unchanged by these operations. CHARGE, EXTERNAL_LOSS, authorized reserve adjustment and reconciliation MUST follow energy-accounting.md.

A positive deficit is a real resource state, not a malformed negative balance. An external loss or reserve increase that creates a deficit MUST be recorded rather than rejected or hidden. Ordinary work MUST stop until reconciliation and current guards permit it again.

When available is zero but deficit is zero, existing compatible authorized work MAY consume its own reservation, provided all other guards pass. When B <= R, mandatory halt takes precedence even if deficit is zero.

A later release MUST NOT erase prior consumption or create battery energy. An identical event retry MUST NOT apply the same accounting delta twice.

## 8. Decision Priority and Commit Boundaries

Evaluate safety and permission guards before authorizing a new operation. The priority order from rba-v0.1.md remains normative:

1. Mandatory halt and invalid safety-critical telemetry.
2. Safety reserve, power and thermal protection.
3. Authorization and mandatory task constraints.
4. Required degradation and accounting reconciliation.
5. Task admission, reuse, execution and verification.
6. Optional upward transitions.

At admission and acceptance, the controller MUST re-evaluate the authoritative current state. A prior eligible plan, a cached assertion of authorization or PASSED verification MUST NOT override newer safety, policy or resource information.

For the integrated reference profile:

- A grant MUST refer to the exact task, attempt, plan and admission commit.
- Dispatch MUST refer to that current grant and the current safety epoch.
- The gate MUST reject stale revisions for proposed commits and stale safety epochs for ordinary permission.
- Acceptance MUST bind the exact candidate, attempt, acceptance specification and current verification record, with reciprocal lifecycle references as required by the Phase 3 schemas.
- A committed acceptance and COMPLETED transition MUST have one logical outcome; no partial acceptance may be represented as completed.
- Evidence-backed accounting for previously dispatched work MAY be committed after cutoff, without implying that new work was dispatched or authorized. Uncertain actual consumption MUST enter UNCERTAIN and keep ordinary permission closed.

The controller MUST enforce safety independently of the reasoning model. Sequential fixtures can test ordering and stale decisions; they cannot prove real transaction atomicity or cutoff latency.

## 9. Phase 4 Reference Profile

The initial reference validator MUST use explicit SIMULATED inputs, a shared event ledger and the release-on-HOLD policy defined in energy-accounting.md. One allocation per task attempt is supported; authorized additional grants MAY augment that allocation without resetting cumulative counters. Retained allocations across HOLD are outside this initial fixture profile.

Existing Phase 1, Phase 2 and Phase 3 fixtures and validators MUST remain part of the validation pipeline. Where older records do not contain Phase 4 ledger or safety epoch references, the integrated fixture MUST explicitly bind their logical equivalents; old schemas MUST NOT be silently reinterpreted as evidence of Phase 4 conformance.

The following table specifies required validation coverage. It is a test contract, not a claim that the tests already exist or pass.

| Case ID | Scenario | Required observable result | Principal invariants |
| --- | --- | --- | --- |
| P4-01 | Shared budget: reserve A=500, then request B=400 with battery=1000 and reserve=200 | First grant commits; second denied; revised grant of 300 may commit at current revision | 018, 019, 020 |
| P4-02 | Available=0, deficit=0; task consumes within its valid allocation | Consumption succeeds once; battery and that allocation decrease equally | 001, 007, 019 |
| P4-03 | Negative, fractional, boolean or out-of-range amount; overconsumption or overrelease | Reject malformed input or invalid operation; no unauthorized delta | 007, 018, 019 |
| P4-04 | Claimed total differs from independently replayed balances | Reject inconsistency | 018 |
| P4-05 | External loss creates positive commitment deficit | Record actual loss; deny ordinary operations; release or reconcile commitments before fresh permission | 021, 029 |
| P4-06 | Release an unused commitment | Battery unchanged; task cumulative consumption unchanged | 019, 023 |
| P4-07 | Authorized safety consumption, ordinary consumption, charge and reserve adjustment | Each event affects only its defined balances; reserve is protected | 001, 018, 019 |
| P4-08 | Duplicate identical committed event | Return original decision; no second application | 022 |
| P4-09 | Conflicting event ID, stale revision or broken causal predecessor | Reject proposal; no unauthorized grant or execution | 020, 022 |
| P4-10 | Emergency before admission or acceptance commit | Revoke permission; reject stale epoch even if prior evidence passed; no new completion | 010, 014, 026 |
| P4-11 | Mandatory halt from boot, all active modes and recovery; checkpoint unavailable | Direct SLEEP_HALT and no ordinary dispatch; cutoff independent of checkpoint | 002, 003, 010, 027 |
| P4-12 | Escalation before or after continuous dwell; eligibility interruption; direct upward skip | Enforce transition guards; reset interrupted timer; reject skip | 003, 011 |
| P4-13 | Charge or restart with active or untrusted emergency latch | No automatic recovery or ordinary permission | 012, 030 |
| P4-14 | Current recovery check succeeds, fails, times out or is interrupted by halt | ECO_REUSE only on valid success; otherwise SLEEP_HALT; no automatic task resumption | 006, 013, 015 |
| P4-15 | HOLD then readmission with prior consumption and retry counts | Fresh attempt and admission; limits preserved; old allocation not double-counted | 008, 015, 023, 029 |
| P4-16 | EXECUTING incompatible with downgraded mode or no valid allocation | No further dispatch; affected task disposition reconciled | 007, 017 |
| P4-17 | Reuse eligible source directly or adapt it; source evidence stale or revoked | Current candidate verification still required; invalid source rejected | 004, 024, 025 |
| P4-18 | Plan excludes verification cost or criterion fails, is missing or contradictory | Deny admission or acceptance as applicable; no COMPLETED | 005, 014, 025, 026 |
| P4-19 | Candidate, attempt, criteria version or acceptance reference mismatched; duplicate acceptance | Reject; no new completed result | 022, 025, 026 |
| P4-20 | Terminal task receives resume request or mode change | Terminal state preserved; no second grant or acceptance | 016 |
| P4-21 | UNCERTAIN accounting, unauthorized reconciliation, charge while uncertain | Block ordinary work and escalation; no manufactured reconciliation | 021, 030 |
| P4-22 | Individual task failure or asset rejection with otherwise safe system | Hold or abort affected task; no mandatory system halt solely for this failure | 028 |
| P4-23 | Delayed accounting for valid pre-cutoff dispatch, compared with attempted new post-cutoff dispatch | Record supported prior consumption once or mark uncertain; deny new dispatch | 010, 019, 022, 030 |
| P4-24 | Task reaches HOLD or terminal state with unspent allocation | Revoke ordinary permission; reconcile consumption and release remainder under reference profile | 015, 016, 029 |
| P4-25 | Missing authorization or safety telemetry; contradictory controller snapshots | Fail closed at the applicable boundary; never create accepted result | 009, 030 |

Numeric invariant references in this table use the RBA-INV- prefix. All cases assume otherwise valid guards unless explicitly varied. P4-01 uses two distinct task instances and the same ledger.

## 10. Validation Contract

The Phase 4 validator MUST:

1. Validate required files and schema contracts before interpreting scenario records.
2. Load a declared initial state and explicit test inputs. Reject malformed events, duplicate JSON keys and non-finite numeric values.
3. Independently replay committed resource events and reconcile lifecycle, mode, authorization, safety and verification references at each relevant step.
4. Evaluate the proposed operation using current guards; compare the derived decision and state with fixture expectations where provided.
5. Distinguish a legal external loss, safe denial, HOLD or mandatory halt from an invariant violation. The former can be expected successful safety behavior.
6. Check that an invalid proposal cannot mutate ordinary balances or grant permission. Safety state changes and authorized accounting corrections remain governed by their own event rules.
7. Exercise each required case with valid baseline data and targeted invalid variants. A negative fixture MUST fail for its intended violation, not merely because unrelated required data or dependencies are missing.
8. Emit a deterministic result identifying the failing invariant, case, event or decision and concise reason. An unexpected denial in a positive case is a test failure.
9. Exit nonzero on unexpected acceptance, unexpected denial, inconsistent replay, missing required coverage or unexpected validation errors.

A validator SHOULD use stable case IDs, invariant IDs and explicit expected violation codes. It MUST NOT obtain verdicts by reading only a supplied expected outcome or PASS flag.

### Suggested diagnostic format

```text
[PASS] P4-02 RBA-INV-019 reserved consumption reconciled
[PASS] P4-09 RBA-INV-022 stale revision rejected as expected
[FAIL] P4-10 RBA-INV-026 acceptance committed after mandatory halt
```

These are illustrative diagnostic lines, not executed results.

## 11. Conformance and Limits

Phase 4 is complete only after the ledger schema, integrated scenario fixtures, replay and invariant validation code, and CI integration are implemented and their required tests pass together with prior phase validation.

The original eight architectural invariants MUST remain covered. Added invariant IDs MUST be traceable to positive and negative test evidence and applicable earlier-phase checks. Coverage MUST NOT be claimed simply because an ID appears in a document or log.

No simulation result establishes physical battery safety, actual energy savings, calibrated thresholds, production authorization, cryptographic authenticity, durable persistence, real concurrent admission safety or hardware cutoff latency. These require separate implementation and empirical validation.

Any discrepancy between companion specifications MUST be resolved explicitly; the validator MUST NOT silently select a weaker safety rule.

**Safety before execution. Accounting before admission. Verification before acceptance. Recovery before readmission.**
