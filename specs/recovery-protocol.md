# RBA Recovery Protocol v0.1

- Target release: v0.1.0
- Status: Draft specification (Phase 2)
- Parent specification: rba-v0.1.md
- Companion specifications: mode-transition-protocol.md, safe-halt-protocol.md, energy-budget-model.md

## 1. Purpose

This protocol defines controlled recovery from SLEEP_HALT.

Restoring energy availability MUST NOT automatically restore reasoning permission or task execution permission.

System recovery and individual task resumption MUST be treated as separate authorization decisions.

## 2. Recovery State Model

```mermaid
stateDiagram-v2
    direction TB
    SLEEP_HALT --> RECOVERY_CHECK: RECOVERY_ENTRY
    RECOVERY_CHECK --> ECO_REUSE: RECOVERY_PASSED
    RECOVERY_CHECK --> SLEEP_HALT: RECOVERY_FAILED
    RECOVERY_CHECK --> SLEEP_HALT: HALT_REQUIRED
```

| State | Ordinary reasoning | Permitted control activity |
| --- | --- | --- |
| SLEEP_HALT | Prohibited | Safety monitoring and recovery eligibility evaluation |
| RECOVERY_CHECK | Prohibited | Bounded safety and integrity checks |
| ECO_REUSE | Conditionally permitted | Normal admission and execution gates |

Direct recovery from SLEEP_HALT to any active reasoning mode is prohibited.

## 3. Default Recovery Profile

| Parameter | Default | Unit |
| --- | ---: | --- |
| halt_soc | 10 | percent |
| recovery_soc | 15 | percent |
| recovery_stable_seconds | 30 | seconds |
| recovery_check_timeout_seconds | 60 | seconds |

Recovery thresholds MUST be consistent with the mode transition profile.

The check timeout MUST be finite and positive. These values are logical simulation parameters, not validated hardware limits.

## 4. Recovery Entry Conditions

All of the following conditions MUST hold continuously before entering RECOVERY_CHECK:

- SOC >= recovery_soc.
- battery_energy_mj > safety_reserve_mj.
- Safety-critical telemetry is valid and fresh.
- Power and thermal conditions safely permit ECO_REUSE.
- ECO_REUSE is explicitly permitted.
- No current mandatory halt condition exists.
- The emergency latch is inactive and its state is trusted.
- No outstanding ordinary commitment deficit exists.
- Recovery is authorized by the appropriate control authority.

Recovery authorization MUST be distinct from emergency latch reset and task execution authorization.

An emergency latch MUST NOT be cleared by charging, timer expiration, or an ordinary restart.

## 5. Stability Timer

The recovery eligibility timer MUST start when all entry conditions first become true in SLEEP_HALT.

The controller MUST use a trusted monotonic clock. The default eligibility duration is 30000 milliseconds.

```text
elapsed_ms = monotonic_ms - recovery_eligible_since_ms
eligible = elapsed_ms >= 30000
```

The timer MUST reset upon any loss of entry eligibility, untrusted observation history, clock epoch change, or recovery failure.

A future timer value, a backward clock change, or an unknown eligibility interval MUST NOT authorize recovery.

Two isolated eligible snapshots MUST NOT be treated as proof of continuous eligibility.

Only a trusted interval established by the controller MAY satisfy the stability requirement.

## 6. Recovery Check

On entry to RECOVERY_CHECK, the controller MUST:

1. Keep ordinary reasoning disabled.
2. Start a new bounded recovery attempt and initialize recovery_check_status to PENDING.
3. Retain the recovery eligibility context for the current attempt.
4. Revalidate current safety and resource conditions.
5. Validate saved state, if selected for restoration.
6. Reconcile outstanding allocations and assess whether held tasks remain eligible for later readmission.

Recovery control operations MUST have an authorized, bounded energy and time allocation. They MUST NOT consume protected energy required for mandatory safety operations.

A check requiring ordinary task reasoning MUST be deferred until task admission is permitted.

| Check | Required result |
| --- | --- |
| Safety | Entry conditions remain continuously satisfied. |
| Authorization | Recovery authorization is current and valid. |
| Persistence | Safety state and emergency latch are trusted. |
| Checkpoint | Selected saved state is complete, intact, and compatible. |
| Accounting | No unresolved accounting uncertainty or commitment deficit. |
| Task isolation | Invalid or unverified task state cannot authorize execution. |

Missing checkpoint data MAY permit a recovery attempt without task restoration.

A failed integrity check on selected saved state MUST fail the current recovery attempt. The invalid state MUST NOT be restored.

An individually invalid held task MAY be isolated without failing system recovery, provided its invalid state cannot affect system safety or authorize execution.

## 7. Recovery Status and Transition Decisions

The controller MUST own the recovery check status. An untrusted or stale PASSED value MUST NOT authorize recovery.

| Current state | Condition | Next state | Reason code |
| --- | --- | --- | --- |
| SLEEP_HALT | Entry conditions and stability satisfied | RECOVERY_CHECK | RECOVERY_ENTRY |
| SLEEP_HALT | Entry not permitted | SLEEP_HALT | None |
| RECOVERY_CHECK | Mandatory halt | SLEEP_HALT | HALT_REQUIRED |
| RECOVERY_CHECK | Eligibility lost, check failed, or timeout | SLEEP_HALT | RECOVERY_FAILED |
| RECOVERY_CHECK | PENDING and all guards remain valid | RECOVERY_CHECK | None |
| RECOVERY_CHECK | PASSED for current attempt and all guards remain valid | ECO_REUSE | RECOVERY_PASSED |

Mandatory halt MUST have priority over a successful check result.

NOT_STARTED is valid before a recovery attempt. It MUST NOT authorize a transition to ECO_REUSE.

Unknown, malformed, or inconsistent recovery status MUST NOT authorize reasoning.

On success, upward eligibility timers MUST restart in ECO_REUSE. Direct escalation to NORMAL or HIGH_POWER is prohibited.

## 8. Failed Recovery and Restart

On recovery failure, the controller MUST:

- Return to SLEEP_HALT.
- Keep inference and task execution disabled.
- Invalidate the current attempt, its check result, and its eligibility timers.
- Retain any active emergency latch.
- Record the failure reason when safely possible.

Recovery MUST NOT retry indefinitely. A subsequent attempt requires renewed authorization and a new continuous stability interval.

A restart of the controller MUST NOT bypass the halted session's recovery requirements.

Untrusted persisted safety state MUST fail closed. An interrupted recovery attempt MUST NOT be treated as completed.

## 9. Task Readmission

Successful system recovery MUST NOT automatically resume a held task.

Before resuming any task, the controller MUST revalidate:

- Current task authorization and user intent.
- Checkpoint integrity, when resuming from saved state.
- Task assumptions and applicable RAS asset validity.
- Required reasoning mode and minimum verification criteria.
- Current energy allocation and execution constraints.

| Task condition | Required disposition |
| --- | --- |
| All readmission checks passed | Eligible for separate admission |
| Mode, energy, or verification resources insufficient | HOLD, if still resumable |
| Authorization revoked or task no longer valid | ABORTED |
| Saved state unusable | HOLD for authorized restart from a valid state, or ABORTED |
| Already terminal | Preserve terminal state |

No result MAY be marked COMPLETED solely because system recovery succeeded.

Previously reserved energy MUST NOT be allocated or deducted twice.

## 10. Recovery Invariants

| ID | Requirement |
| --- | --- |
| RBA-REC-001 | Charging alone MUST NOT authorize recovery. |
| RBA-REC-002 | Recovery MUST require valid continuous eligibility and authorization. |
| RBA-REC-003 | Ordinary reasoning MUST NOT execute in RECOVERY_CHECK. |
| RBA-REC-004 | Mandatory halt MUST override recovery success. |
| RBA-REC-005 | Only a valid current recovery attempt MAY enter ECO_REUSE. |
| RBA-REC-006 | Failure or timeout MUST return to SLEEP_HALT and invalidate the attempt. |
| RBA-REC-007 | Held tasks MUST undergo separate readmission. |
| RBA-REC-008 | Recovery MUST NOT weaken safety, authorization, or verification requirements. |

## 11. Phase 2 Validation Targets

| Scenario | Expected result |
| --- | --- |
| SOC = 14 percent | SLEEP_HALT |
| SOC = 15 percent; eligibility duration = 29 s | SLEEP_HALT |
| SOC = 15 percent; eligibility duration = 30 s; all guards satisfied | RECOVERY_CHECK |
| SOC = 100 percent; emergency latch active | SLEEP_HALT |
| Recovery pending within its permitted duration | RECOVERY_CHECK |
| Recovery check passed; all guards satisfied | ECO_REUSE |
| Emergency request during recovery | SLEEP_HALT |
| Recovery check failed or timed out | SLEEP_HALT |
| Recovery interrupted by restart | No automatic resumption |
| Held task after successful system recovery | HOLD until separately readmitted |

All examples assume the default profile and otherwise valid conditions unless stated.

## 12. Implementation Boundary

Phase 2 MUST validate the logical recovery state machine, trusted timers, current-attempt status, and emergency latch handling.

The reference implementation MAY simulate authorization and integrity checks using trusted test inputs. This does not establish production authentication, checkpoint integrity, or persistent storage guarantees.

Detailed task lifecycle, RAS verification, and integrated energy accounting are deferred to Phases 3 and 4.

Physical recovery conditions and timing require separate hardware-specific validation.

**Recover the system first. Readmit the task separately.**
