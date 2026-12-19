# RBA Mode Transition Protocol v0.1

- Target release: v0.1.0
- Status: Draft specification
- Parent specification: rba-v0.1.md
- Companion specification: energy-budget-model.md

## 1. Purpose

This protocol defines deterministic operating-mode transitions for RBA under energy, power, thermal, and safety constraints.

System operating modes MUST remain separate from individual task lifecycle states.

Activation requires conditions. Required degradation and emergency halt MUST NOT be delayed by dwell time.

## 2. States

| State | Classification | Reasoning permitted |
| --- | --- | --- |
| BOOT_CHECK | Transitional control state | No |
| HIGH_POWER | Active operating mode | Bounded deep reasoning |
| NORMAL | Active operating mode | Standard reasoning |
| ECO_REUSE | Active operating mode | Verified asset reuse and lightweight reasoning |
| SLEEP_HALT | Halted operating mode | No |
| RECOVERY_CHECK | Transitional control state | No |

An active mode defines the maximum permitted class of reasoning. It does not independently authorize any task.

A task requiring more resources than its allocation MUST be held or aborted without necessarily halting the entire system.

## 3. State Transition Diagram

```mermaid
stateDiagram-v2
    direction TB

    [*] --> BOOT_CHECK

    BOOT_CHECK --> HIGH_POWER: High entry permitted
    BOOT_CHECK --> NORMAL: Normal entry permitted
    BOOT_CHECK --> ECO_REUSE: Eco entry permitted
    BOOT_CHECK --> SLEEP_HALT: Boot denied

    HIGH_POWER --> NORMAL: Required degradation
    HIGH_POWER --> ECO_REUSE: Direct degradation
    NORMAL --> ECO_REUSE: Required degradation

    ECO_REUSE --> NORMAL: Upward conditions met
    NORMAL --> HIGH_POWER: Upward conditions met

    HIGH_POWER --> SLEEP_HALT: Halt required
    NORMAL --> SLEEP_HALT: Halt required
    ECO_REUSE --> SLEEP_HALT: Halt required

    SLEEP_HALT --> RECOVERY_CHECK: Recovery entry permitted
    RECOVERY_CHECK --> ECO_REUSE: Recovery passed
    RECOVERY_CHECK --> SLEEP_HALT: Recovery failed or halt required
```

Remaining in the current state is permitted when no transition is required or authorized.

This diagram describes logical operating modes. Checkpointing and task suspension are separate procedures and MUST NOT introduce an obstacle to emergency halt.

## 4. Simulation Configuration

| Parameter | Default | Unit |
| --- | ---: | --- |
| high_down_soc | 80 | percent |
| high_up_soc | 85 | percent |
| normal_down_soc | 40 | percent |
| normal_up_soc | 48 | percent |
| halt_soc | 10 | percent |
| recovery_soc | 15 | percent |
| upward_dwell_seconds | 30 | seconds |
| recovery_stable_seconds | 30 | seconds |

The SOC thresholds MUST satisfy:

```text
0 <= halt_soc < recovery_soc < normal_down_soc
normal_down_soc < normal_up_soc < high_down_soc
high_down_soc < high_up_soc <= 100
```

Durations MUST be finite and nonnegative. Default values are illustrative simulation parameters, not validated hardware limits.

## 5. Controller Inputs

A transition decision MUST use a consistent control snapshot containing:

- Current control state.
- Validity and freshness of safety-critical telemetry.
- SOC, expressed as a percentage from 0 to 100.
- Conservative battery energy and required safety reserve.
- Available budget and outstanding commitment deficit.
- Power and thermal constraints.
- Emergency stop request and persistent emergency latch.
- Permission to operate in each active mode.
- Monotonic time and upward eligibility timers.
- Recovery authorization and recovery check status.

Unknown or malformed safety-critical inputs MUST be handled as unsafe.

Mode permissions MUST reflect current resource and safety restrictions. A permission flag MUST NOT override a mandatory SOC or reserve limit.

## 6. Decision Priority

| Priority | Rule |
| ---: | --- |
| 1 | Mandatory halt, emergency request, emergency latch, or invalid safety-critical telemetry. |
| 2 | Protected energy, power, and thermal constraints. |
| 3 | Required degradation or commitment deficit reconciliation. |
| 4 | Current-state maintenance and task admission under applicable authorization and budget rules. |
| 5 | Optional upward mode transition. |

Only one operating-state transition MAY be committed per decision cycle.

A required halt MUST override every upward, downward, boot, and recovery transition.

If a commitment deficit exists without a mandatory halt condition, ordinary reasoning MUST be suspended until commitments are reconciled. The controller MUST NOT escalate or admit new work during this period. A permitted operating mode MAY remain selected while its execution gate is closed.

## 7. Mandatory Halt Conditions

Under the default profile, halt is required if any of the following applies:

- An emergency stop is requested.
- The emergency latch remains active.
- Safety-critical telemetry is invalid, unknown, or stale.
- SOC is at or below halt_soc.
- battery_energy_mj is at or below safety_reserve_mj.
- A critical power or thermal restriction requires shutdown.
- No active operating mode is safely permitted when active operation is required.

When halt is required, BOOT_CHECK, HIGH_POWER, NORMAL, ECO_REUSE, and RECOVERY_CHECK MUST transition directly to SLEEP_HALT. SLEEP_HALT MUST remain halted.

Inference permission MUST be revoked immediately at the logical controller boundary. A physical implementation MUST independently enforce the cutoff.

A charge event MUST NOT automatically clear an emergency latch.

## 8. Boot Selection

BOOT_CHECK MUST prohibit new inference.

If a previously halted session requires recovery, reboot MUST NOT bypass the halt or recovery requirements.

For a fresh boot, select the highest permitted operating mode using the following ordered rules:

| Order | Guard | Target |
| ---: | --- | --- |
| 1 | Mandatory halt condition | SLEEP_HALT |
| 2 | SOC >= high_up_soc and HIGH_POWER permitted | HIGH_POWER |
| 3 | SOC >= normal_up_soc and NORMAL permitted | NORMAL |
| 4 | SOC > halt_soc and ECO_REUSE permitted | ECO_REUSE |
| 5 | No valid entry mode | SLEEP_HALT |

Upward dwell timers apply to escalation between active operating modes, not fresh boot selection.

No task MAY execute before the task admission and execution gates authorize it.

## 9. Required Degradation

The controller MUST evaluate downward transitions before upward transitions.

| From | Guard | Target |
| --- | --- | --- |
| HIGH_POWER | SOC < normal_down_soc or only ECO_REUSE is permitted | ECO_REUSE, if permitted |
| HIGH_POWER | SOC < high_down_soc or HIGH_POWER no longer permitted | NORMAL, if SOC >= normal_down_soc and NORMAL is permitted; otherwise ECO_REUSE if permitted |
| NORMAL | SOC < normal_down_soc or NORMAL no longer permitted | ECO_REUSE, if permitted |
| Any active mode | No permissible current or lower mode | SLEEP_HALT |

Mandatory halt conditions take precedence over this table.

Direct degradation MUST be allowed. The controller MUST NOT require a HIGH_POWER to NORMAL transition before ECO_REUSE when immediate lower-mode operation is required.

At exactly high_down_soc or normal_down_soc, SOC alone does not require degradation.

Power or thermal constraints MAY require degradation independently of SOC. A critical restriction requiring halt MUST NOT be treated as merely a mode preference.

## 10. Upward Transitions and Hysteresis

| From | SOC guard | Target |
| --- | --- | --- |
| ECO_REUSE | SOC >= normal_up_soc | NORMAL |
| NORMAL | SOC >= high_up_soc | HIGH_POWER |

Both transitions additionally require:

- No mandatory halt or unresolved emergency latch.
- The target mode is permitted by current resource and safety conditions.
- Positive unallocated reasoning energy.
- No outstanding commitment deficit.
- Continuous eligibility for upward_dwell_seconds.

An upward eligibility timer MUST start when all applicable upward conditions first become true. It MUST reset when any condition fails or when the source state changes.

The controller MUST use a monotonic clock. Discontinuous or invalid timer data MUST NOT authorize escalation.

Only one upward level MAY be entered per transition. Direct ECO_REUSE to HIGH_POWER escalation is prohibited.

```math
H_{high} = high_{up}-high_{down}=5
```

```math
H_{normal} = normal_{up}-normal_{down}=8
```

The default hysteresis widths are 5 and 8 percentage points, respectively.

Dwell time MUST NOT obstruct required degradation or emergency halt.

## 11. Safe Halt and Recovery

SLEEP_HALT MUST prohibit inference. Safety-related housekeeping MAY continue under the separate safety reserve policy.

Checkpointing MAY be attempted after inference permission is revoked, only if safe and bounded. Emergency cutoff MUST NOT wait for checkpoint completion.

Recovery entry requires all of the following:

- SOC >= recovery_soc.
- battery_energy_mj > safety_reserve_mj.
- Valid and fresh safety-critical telemetry.
- Safe power and thermal conditions.
- No current mandatory halt condition.
- ECO_REUSE is permitted.
- No outstanding commitment deficit.
- Authorized recovery.
- Emergency latch cleared through an authorized procedure, if applicable.
- Continuous eligibility for recovery_stable_seconds.

The recovery timer MUST reset upon any loss of eligibility.

SLEEP_HALT MAY transition to RECOVERY_CHECK only when recovery entry conditions hold.

RECOVERY_CHECK MUST prohibit new reasoning and revalidate current safety conditions, authorization, saved state, task assumptions, and resource budgets.

| Recovery result | Target |
| --- | --- |
| Checks pending and entry conditions remain valid | RECOVERY_CHECK |
| Checks passed and entry conditions remain valid | ECO_REUSE |
| Checks failed or entry conditions lost | SLEEP_HALT |

Successful recovery MUST NOT directly enter NORMAL or HIGH_POWER. Upward eligibility timers MUST restart on entry to ECO_REUSE.

A held task MUST NOT automatically resume solely because the operating mode has recovered.

## 12. Cross-State and Budget Constraints

- An active mode MUST NOT bypass individual task authorization or budget admission.
- Zero unallocated energy alone MUST NOT halt already admitted tasks that can safely execute within their remaining allocations.
- A commitment deficit MUST block ordinary execution until reconciled.
- Entering SLEEP_HALT MUST revoke inference permission and reconcile affected tasks to HOLD or ABORTED.
- No unfinished task MAY be marked COMPLETED merely because the operating mode changes.
- BOOT_CHECK and RECOVERY_CHECK MUST NOT permit task reasoning.

## 13. Boundary and Scenario Examples

All examples assume the default configuration and valid non-SOC conditions unless specified.

| Current state | Input or event | Expected next state |
| --- | --- | --- |
| BOOT_CHECK | SOC = 90 | HIGH_POWER |
| BOOT_CHECK | SOC = 48 | NORMAL |
| BOOT_CHECK | SOC = 40 | ECO_REUSE |
| BOOT_CHECK | SOC = 10 | SLEEP_HALT |
| HIGH_POWER | SOC = 80 | HIGH_POWER |
| HIGH_POWER | SOC = 79 | NORMAL |
| HIGH_POWER | SOC = 30 | ECO_REUSE |
| NORMAL | SOC = 40 | NORMAL |
| NORMAL | SOC = 39 | ECO_REUSE |
| ECO_REUSE | SOC = 45 | ECO_REUSE |
| ECO_REUSE | SOC = 48; dwell = 29 s | ECO_REUSE |
| ECO_REUSE | SOC = 48; dwell = 30 s | NORMAL |
| NORMAL | SOC = 85; dwell = 30 s; target permitted | HIGH_POWER |
| HIGH_POWER | Emergency stop during dwell | SLEEP_HALT |
| SLEEP_HALT | SOC = 14 | SLEEP_HALT |
| SLEEP_HALT | SOC = 90; emergency latch active | SLEEP_HALT |
| SLEEP_HALT | SOC = 15; recovery entry conditions met | RECOVERY_CHECK |
| RECOVERY_CHECK | Recovery passed | ECO_REUSE |
| RECOVERY_CHECK | Recovery failed | SLEEP_HALT |

## 14. Transition Invariants

| ID | Requirement |
| --- | --- |
| RBA-MODE-001 | Exactly one control state MUST be selected at a time. |
| RBA-MODE-002 | Mandatory halt MUST override all other transition decisions. |
| RBA-MODE-003 | Required degradation MUST NOT be delayed by upward dwell time. |
| RBA-MODE-004 | Upward transitions MUST satisfy hysteresis and continuous eligibility. |
| RBA-MODE-005 | Direct upward skipping MUST be prohibited. |
| RBA-MODE-006 | Halt, boot check, and recovery check MUST prohibit inference. |
| RBA-MODE-007 | Emergency latch MUST NOT clear through charging alone. |
| RBA-MODE-008 | Recovery MUST pass through RECOVERY_CHECK and enter ECO_REUSE. |
| RBA-MODE-009 | Mode changes MUST NOT bypass task authorization or budget constraints. |
| RBA-MODE-010 | A commitment deficit MUST prohibit escalation and ordinary execution until reconciled. |

## 15. Validation Plan

Phase 1 MUST validate basic state names, transition topology, SOC boundaries, mandatory halt priority, and invalid transition rejection.

Phase 2 MUST validate continuous dwell timing, timer reset, emergency latch behavior, safe halt, and recovery.

Phase 3 MUST validate mode and task-state consistency.

Phase 4 MUST validate integrated energy accounting, commitment reconciliation, and all applicable invariants.

A structurally valid transition record does not establish runtime conformance.

## 16. Limitations

This protocol specifies logical transitions and reference simulations.

Actual power cutoff latency, battery safety thresholds, telemetry freshness limits, and thermal behavior require hardware-specific implementation and empirical validation.

**Activation is conditional. Required safety halt must never be obstructed.**
