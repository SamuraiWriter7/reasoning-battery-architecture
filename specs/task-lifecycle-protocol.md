# RBA Task Lifecycle Protocol v0.1

- Target release: v0.1.0
- Status: Draft specification (Phase 3)
- Parent specification: rba-v0.1.md
- Companion specifications: mode-transition-protocol.md, energy-budget-model.md, ras-reuse-policy.md, safe-halt-protocol.md, recovery-protocol.md

## 1. Purpose

RBA MUST manage the lifecycle of each reasoning task independently of the system operating mode.

A task that cannot execute within its authorized resources MUST be held or aborted without requiring a system-wide halt unless a mandatory system safety condition exists.

A change in operating mode MUST NOT by itself authorize execution, resume a task, or establish result acceptance.

## 2. Task Identity and States

Each task instance MUST have a unique task identifier and a reference to its authorized intent, constraints, and acceptance criteria.

| State | Meaning |
| --- | --- |
| PENDING | Awaiting admission; no ordinary task execution permitted. |
| EXECUTING | Performing admitted work within a valid allocation. |
| VERIFYING | Evaluating a candidate result against mandatory acceptance criteria. |
| COMPLETED | A current result has passed verification and been accepted. |
| HOLD | Suspended; no automatic execution or verification permitted. |
| ABORTED | Terminated without an accepted result. |

New task instances MUST begin in PENDING.

COMPLETED and ABORTED are terminal for the same task instance. A new request to repeat terminal work MUST create a new task instance, not reopen the original.

## 3. Dual State Machine

The Energy State Machine selects the permitted operating mode. The Task State Machine governs whether each task may execute.

```mermaid
stateDiagram-v2
    direction TB
    [*] --> PENDING
    PENDING --> EXECUTING: Admission granted
    PENDING --> HOLD: Temporary deferral
    PENDING --> ABORTED: Authorization denied or terminated
    EXECUTING --> VERIFYING: Candidate result ready
    EXECUTING --> HOLD: Execution suspended
    EXECUTING --> ABORTED: Execution terminated
    VERIFYING --> COMPLETED: Verification passed and accepted
    VERIFYING --> HOLD: Verification deferred or retry permitted
    VERIFYING --> ABORTED: Verification failed without permitted retry
    HOLD --> PENDING: Authorized readmission request
    HOLD --> ABORTED: Cancelled, expired, or no longer valid
    COMPLETED --> [*]
    ABORTED --> [*]
```

Only the transitions listed in Section 4 are permitted. Maintaining the same state is not a lifecycle transition and MUST NOT reset any resource or retry limit.

## 4. Transition Contract

| From | To | Required condition |
| --- | --- | --- |
| PENDING | EXECUTING | All admission guards satisfied; allocation and execution permission granted. |
| PENDING | HOLD | Admission currently unavailable and future readmission permitted. |
| PENDING | ABORTED | Task authorization denied, cancellation, expiration, or no permitted future execution. |
| EXECUTING | VERIFYING | Candidate result available; current permission, mode, and verification allocation remain valid. |
| EXECUTING | HOLD | Execution permission revoked or suspended; future readmission permitted. |
| EXECUTING | ABORTED | Task terminated, authorization revoked, or continuation prohibited. |
| VERIFYING | COMPLETED | Current mandatory verification passed and result acceptance committed. |
| VERIFYING | HOLD | Verification cannot finish or a bounded retry is permitted; future readmission permitted. |
| VERIFYING | ABORTED | Verification failed without an authorized retry, or task terminated. |
| HOLD | PENDING | Authorized readmission request accepted for fresh admission checks. |
| HOLD | ABORTED | Task cancelled, expired, unauthorized, or no longer resumable. |

No direct HOLD to EXECUTING, HOLD to VERIFYING, PENDING to COMPLETED, or EXECUTING to COMPLETED transition is permitted.

A retry requiring new reasoning MUST return through HOLD and PENDING. It MUST NOT bypass fresh resource admission or reset cumulative limits.

## 5. Cross-State Constraints

| Energy state | Ordinary execution and result verification |
| --- | --- |
| HIGH_POWER | Permitted only for an admitted compatible task. |
| NORMAL | Permitted only for an admitted compatible task. |
| ECO_REUSE | Permitted only for an admitted compatible reuse or lightweight plan. |
| BOOT_CHECK | Prohibited. |
| RECOVERY_CHECK | Prohibited. |
| SLEEP_HALT | Prohibited. |

An EXECUTING or VERIFYING task MUST have an active operating mode, effective authorization, and a valid allocation covering its next operation.

A task MAY remain PENDING or HOLD while ordinary reasoning is prohibited. New execution admission MUST be withheld until all guards permit it.

Terminal task states MUST remain unchanged during mode transitions.

An operating-mode downgrade MUST suspend any incompatible work before further ordinary computation. A compatible task MAY continue only if its current plan, allocation, authorization, and verification requirements remain valid.

## 6. Admission and Plan Selection

Before PENDING to EXECUTING, the controller MUST establish:

- Valid current safety telemetry and an active compatible mode.
- No mandatory halt or unresolved commitment deficit.
- Effective task authorization and current user intent.
- A feasible execution strategy under ras-reuse-policy.md.
- A conservative energy requirement including mandatory verification.
- An atomic allocation grant or a validated existing allocation.
- Finite execution, discovery, and retry limits.

Ordinary resource-consuming discovery MUST NOT execute merely because a task is PENDING. It MUST be performed under separately admitted work or within an admitted bounded discovery plan. A resulting plan change MUST be re-evaluated and any allocation change authorized before execution.

The budget check, allocation grant, and permission to enter EXECUTING MUST be coordinated to prevent competing admissions or stale decisions from exceeding the available budget.

Phase 2 ADMIT is a preflight eligibility decision; it does not create an allocation or authorize task execution. Phase 3 MUST require a distinct successful allocation and admission commit before entering EXECUTING.

| Controller decision | Lifecycle effect |
| --- | --- |
| ADMIT | Enter EXECUTING only after admission commit. |
| HOLD | Enter or remain HOLD when future execution is permitted. |
| ABORT | Enter ABORTED if not already terminal. |
| HALT | Revoke ordinary execution permission and apply Section 9. |
| REEVALUATE | Reconsider a permitted alternative within bounds; no new execution permission. |
| NOT_REQUESTED | No task admission transition. |

These decisions are not additional lifecycle states.

## 7. Verification and Acceptance

An execution result is a candidate until required verification has passed.

The controller MUST enter VERIFYING before accepting any result, including direct reuse of a previously verified RAS asset.

Verification MUST use the applicable task-specific minimum acceptance criteria, current evidence, and its authorized allocation. It MUST NOT be omitted or weakened because energy is scarce.

If mandatory verification has failed, is incomplete, or cannot be afforded, the task MUST NOT become COMPLETED.

The accepted result MUST correspond to the exact candidate and current verification evidence.

At the acceptance boundary, the controller MUST recheck current authorization, safety, applicability, and validity. Acceptance and the transition to COMPLETED MUST be coordinated so that an intervening halt, revocation, or invalidation cannot authorize a new accepted result.

A candidate result MUST NOT be represented as completed or verified before acceptance.

## 8. Hold, Abort, and Retry

HOLD preserves the possibility of later readmission, not permission to continue. Ordinary execution and verification MUST cease.

Examples of HOLD conditions include:

- Insufficient budget or verification resources.
- Incompatible operating mode.
- Temporary loss of asset applicability or validity.
- An authorized bounded retry after verification failure.
- A safety halt when later resumption is permitted.

ABORTED is required when a task is cancelled, its authorization is revoked or definitively denied, it expires, or no permitted execution or resumption remains.

Each task MUST have finite retry, execution, and applicable time and energy limits. An authorized retry MUST account for previous consumption and attempts. HOLD, charging, mode changes, and recovery MUST NOT reset these limits.

HOLD MUST NOT cause automatic inference, unbounded polling, or repeated retry attempts. Readmission requires an authorized request or a separately authorized bounded scheduling policy.

## 9. Mandatory Halt and Recovery

Mandatory halt overrides every ordinary task action, including discovery, adaptation, verification, and result acceptance.

The system MUST revoke ordinary task execution permission before optional checkpointing or reconciliation. It MUST NOT delay emergency cutoff to record task state.

Nonterminal tasks affected by halt MUST be reconciled to HOLD if future resumption remains permitted, otherwise ABORTED. Terminal states MUST be preserved.

While reconciliation is pending, no affected task may execute or be accepted.

Successful system recovery MUST NOT resume a task.

Before HOLD to PENDING and subsequent admission, the controller MUST revalidate current intent, authorization, task validity, saved state if used, RAS evidence, resource constraints, and remaining cumulative limits.

An invalid checkpoint MUST NOT authorize restoration. An authorized restart from a valid state MAY be considered within the remaining task limits.

## 10. Allocation Lifecycle

All ordinary task allocations MUST comply with energy-budget-model.md.

During execution and verification, consumption MUST remain within the task's unspent allocation. A positive commitment deficit MUST disable ordinary execution until reconciliation.

When entering HOLD, remaining allocation SHOULD be released after known consumption is reconciled unless retention is explicitly authorized.

When entering COMPLETED or ABORTED, remaining allocation MUST be released after ordinary execution permission is disabled and known consumption is reconciled.

Releasing a reservation MUST NOT be treated as charging or physical energy recovery.

A retained allocation MUST be validated and counted exactly once on readmission. Unresolved accounting uncertainty MUST block subsequent ordinary execution until reconciled.

Full cross-task energy-event accounting is specified in Phase 4.

## 11. Minimum Lifecycle Record

A lifecycle transition record MUST identify at least:

- Task instance identifier.
- Transition identifier and causal ordering or sequence.
- Previous and next task state.
- Current Energy State Machine state.
- Transition reason and applicable controller decision.
- Task authorization and execution-plan references.
- Allocation reference when applicable.
- Candidate and verification evidence references when applicable.
- Retry and remaining limit information.

The controller MUST prevent duplicate or stale transition events from granting execution or accepting a result again.

Missing or contradictory required evidence MUST block the affected transition. Logging failure MUST NOT delay mandatory halt.

This section defines a logical record contract. The machine-readable representation is specified separately.

## 12. Invariants

| ID | Requirement |
| --- | --- |
| RBA-TASK-001 | Task lifecycle and energy mode MUST be independently represented. |
| RBA-TASK-002 | EXECUTING and VERIFYING require effective permission, active compatible mode, and valid allocation. |
| RBA-TASK-003 | Mandatory halt MUST revoke ordinary execution without waiting for task completion or logging. |
| RBA-TASK-004 | HOLD MUST return through PENDING before execution can resume. |
| RBA-TASK-005 | COMPLETED requires current mandatory verification and acceptance. |
| RBA-TASK-006 | COMPLETED and ABORTED MUST be terminal for the task instance. |
| RBA-TASK-007 | Retry and resource limits MUST NOT reset through HOLD or recovery. |
| RBA-TASK-008 | Allocation retention, release, and readmission MUST NOT double-count energy. |
| RBA-TASK-009 | Individual task failure MUST NOT require system halt without a system safety condition. |
| RBA-TASK-010 | Invalid or duplicate transitions MUST NOT grant permission or manufacture completion. |

## 13. Phase 3 Validation Targets

- Admission and mandatory result verification.
- Distinction between preflight eligibility and committed admission.
- Reuse in ECO_REUSE and HOLD for an unaffordable task.
- Rejection of forbidden lifecycle transitions.
- Unauthorized task abort.
- Mode degradation and suspension of incompatible work.
- Mandatory halt during execution or verification.
- Explicit readmission through PENDING after recovery.
- Rejection of stale verification evidence and unauthorized retries.
- Preservation of terminal states and cumulative limits.

## 14. Limitations

This specification defines logical task lifecycle behavior. The reference simulation does not certify physical interruption latency, durable event storage, actual authorization, or concurrent allocation safety.

Phase 3 MUST exercise lifecycle transition guards using logical test data. Phase 4 extends validation to integrated energy accounting, reconciliation, and event integrity.

**A mode permits a class of reasoning; only admission permits a task.**
