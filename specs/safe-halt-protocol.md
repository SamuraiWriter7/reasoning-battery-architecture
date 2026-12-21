# RBA Safe Halt Protocol v0.1

- Target release: v0.1.0
- Status: Draft specification (Phase 2)
- Parent specification: rba-v0.1.md
- Companion specifications: mode-transition-protocol.md, energy-budget-model.md

## 1. Purpose

This protocol defines how RBA suspends reasoning when continued operation is unsafe.

Activation is conditional. Required safety halt MUST NOT be obstructed by dwell time, task completion, checkpointing, or recovery procedures.

System halt and individual task suspension MUST remain separate.

## 2. Halt Triggers

The controller MUST evaluate mandatory halt conditions before any ordinary reasoning or mode transition.

| Halt cause | Condition |
| --- | --- |
| EMERGENCY_STOP_REQUESTED | An emergency stop has been requested. |
| EMERGENCY_LATCH_ACTIVE | An emergency latch remains active. |
| INVALID_TELEMETRY | Safety-critical telemetry is invalid, unknown, or stale. |
| SOC_AT_OR_BELOW_HALT | SOC is at or below halt_soc. |
| SAFETY_RESERVE_REACHED | battery_energy_mj <= safety_reserve_mj. |
| CRITICAL_POWER | A critical power restriction requires halt. |
| CRITICAL_THERMAL | A critical thermal restriction requires halt. |
| EXTERNAL_HALT_REQUIRED | An independent safety authority requires halt. |
| NO_PERMITTED_MODE | No appropriate safe operating mode is available when operation is required. |

The default halt_soc is 10 percent in the reference simulation.

Insufficient energy for a particular task alone MUST NOT require system halt. Verified reuse, permitted degradation, or task HOLD MAY be considered without weakening authorization or verification requirements.

An outstanding commitment deficit MUST block ordinary execution pending reconciliation, even if the operating mode remains active.

## 3. Halt Procedure

A mandatory halt MUST transition every active operating mode, BOOT_CHECK, and RECOVERY_CHECK directly to SLEEP_HALT.

A system already in SLEEP_HALT MUST remain halted.

For a new halt transition, the transition reason MUST be HALT_REQUIRED and all detected halt causes MUST be retained when safely recordable.

The following requirements apply at the logical halt boundary:

1. Revoke admission and ordinary execution permission.
2. Enter SLEEP_HALT and invalidate active upward and recovery timers.
3. Initiate any required independent cutoff without waiting for software housekeeping.
4. Attempt bounded checkpointing only if permitted by Section 5.
5. Reconcile task states and energy commitments when safe.

Steps 1 through 3 MUST NOT depend on the completion of steps 4 or 5. Physical safety enforcement MUST NOT depend on the availability of the reasoning controller.

No reasoning, log write, lock, checkpoint, or acknowledgement MAY delay a required emergency cutoff.

## 4. Emergency Latch

An emergency stop request MUST activate a persistent emergency latch.

The latch MUST remain effective after the initiating request is withdrawn, after charging, and across controller restarts.

An unknown or untrusted persisted safety state MUST prevent reasoning and recovery until resolved through an authorized procedure.

The emergency latch MAY be cleared only by an authorized reset after the initiating emergency condition is resolved and current safety conditions are checked.

A reset MUST NOT directly authorize inference or resume a task. The system MUST remain in SLEEP_HALT until the separate recovery protocol permits recovery.

If durable latch recording is unavailable, the controller MUST fail closed; recording failure MUST NOT delay cutoff.

## 5. Optional Checkpoint

Checkpointing is safety-related housekeeping, not ordinary reasoning.

A checkpoint MAY be attempted only after ordinary execution permission is revoked and only when:

- Immediate cutoff is not required.
- Safety-critical telemetry is valid.
- Checkpointing is explicitly permitted by the safety policy.
- A conservative checkpoint energy bound and finite time limit are known.
- Protected energy needed for mandatory safety operations remains available.

For safety-budget accounting, define the following nonnegative integer energies in mJ:

- E_safe: remaining energy available for authorized safety operations.
- E_min: energy that must remain protected for mandatory safety operations.
- E_cp: conservative additional energy required for checkpointing.

E_safe MUST NOT exceed the lesser of conservative remaining battery energy and the remaining safety reserve.

Checkpoint admission requires:

```math
E_{cp} \le \max(0,E_{safe}-E_{min})
```

E_safe MUST account for other outstanding safety commitments without double deduction.

The checkpoint attempt MUST stop if its time limit, allocation, or safety conditions are violated.

A failed, incomplete, or unverified checkpoint MUST NOT be treated as valid. Missing checkpoint data MUST NOT prevent halt.

The safety reserve MUST NOT be counted as ordinary reasoning energy or deducted twice.

## 6. Task Reconciliation

The halt procedure MUST prevent all affected ordinary reasoning tasks from continuing execution or verification.

| Task condition | Required disposition |
| --- | --- |
| Unfinished and eligible for later revalidation | HOLD |
| Unfinished and unauthorized, cancelled, or non-resumable | ABORTED |
| Already COMPLETED or ABORTED | Preserve terminal state |

HOLD alone MUST NOT imply checkpoint availability or resume authorization.

Outstanding ordinary allocations MUST be reconciled against known consumption. Unused allocations MUST be released unless explicitly authorized for a held task. Releasing an allocation MUST NOT be recorded as charging.

Unresolved accounting uncertainty MUST block subsequent execution until reconciled.

## 7. Recovery Boundary

SLEEP_HALT MUST prohibit new ordinary reasoning.

Charging, a cleared emergency latch, or a saved checkpoint alone MUST NOT authorize restart.

Recovery MUST pass through RECOVERY_CHECK and revalidate current safety, saved state if used, authorization, task assumptions, and remaining energy.

A successful recovery MAY enter ECO_REUSE only. Tasks MUST be separately readmitted before execution.

## 8. Safety Invariants

| ID | Requirement |
| --- | --- |
| RBA-HALT-001 | Every mandatory halt MUST override boot, escalation, degradation, and recovery decisions. |
| RBA-HALT-002 | Halted operation MUST prohibit ordinary reasoning and verification. |
| RBA-HALT-003 | Emergency cutoff MUST NOT depend on checkpoint success or dwell time. |
| RBA-HALT-004 | Emergency latch state MUST survive restart or fail closed. |
| RBA-HALT-005 | Optional checkpointing MUST preserve mandatory safety energy and obey bounded time and energy limits. |
| RBA-HALT-006 | Unfinished tasks MUST NOT be marked COMPLETED by halt. |
| RBA-HALT-007 | Resetting the emergency latch MUST NOT bypass recovery or task readmission. |

## 9. Phase 2 Validation Targets

- Mandatory halt from every active and transitional check state.
- Halt priority during upward dwell and recovery.
- Emergency latch persistence and rejection of unauthorized reset.
- No automatic restart after charging or reboot.
- Checkpoint rejection when immediate cutoff is required or safety bounds are insufficient.
- Safe handling of incomplete or unavailable checkpoints.
- Distinction between a task budget shortfall and a mandatory system halt.

Full task reconciliation and integrated energy accounting are deferred to Phases 3 and 4.

## 10. Limitations

This specification defines logical behavior and simulation targets. It does not certify physical cutoff, battery protection, checkpoint energy estimates, or hardware safety.

Physical limits, independent cutoff mechanisms, persistence guarantees, and safety timing require implementation-specific validation.

**Preserve safety before preserving reasoning state.**
