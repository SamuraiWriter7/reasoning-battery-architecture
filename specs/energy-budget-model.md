# RBA Energy Budget Model v0.1

- Target release: v0.1.0
- Status: Draft specification
- Parent specification: rba-v0.1.md
- Scope: Logical energy budgeting and reference simulation

## 1. Purpose

This specification defines how RBA calculates, allocates, consumes, and protects energy resources.

Reasoning capacity MUST be distinguished from available reasoning energy. A capable model MUST NOT execute a task unless the task can satisfy its authorization, energy, power, and verification requirements.

## 2. Units and Accounting Boundary

The reference simulation MUST use integer millijoules (mJ) for all energy quantities.

- 1 J = 1000 mJ.
- 1 Wh = 3600000 mJ.
- State of charge (SOC) is expressed as a percentage from 0 to 100.
- SOC is not an energy quantity.

All values MUST refer to the same system boundary and accounting snapshot.

Available and measured energy MUST be finite and nonnegative. Conservative conversion MUST round available energy down and required energy up.

Invalid or unknown safety-critical input MUST prevent ordinary reasoning admission.

## 3. Budget Variables

| Symbol | Reference field | Definition |
| --- | --- | --- |
| E_battery | battery_energy_mj | Conservative usable remaining energy, before the RBA safety reserve is excluded. |
| E_reserve | safety_reserve_mj | Protected remaining energy for safety functions. |
| E_budget | reasoning_budget_mj | Remaining ordinary reasoning energy before task commitments. |
| E_committed | committed_energy_mj | Sum of all outstanding unspent ordinary reasoning allocations. |
| E_available | available_energy_mj | Remaining unallocated ordinary reasoning energy. |
| E_req | requested_energy_mj | Conservative estimate for a proposed new or additional allocation. |
| E_deficit | commitment_deficit_mj | Outstanding commitments exceeding the ordinary reasoning budget. |

The safety reserve MUST NOT be included in ordinary task commitments.

## 4. Budget Equations

```math
E_{budget} = \max(0,E_{battery}-E_{reserve})
```

```math
E_{committed} = \sum_{i=1}^{n} A_i
```

```math
E_{available} = \max(0,E_{budget}-E_{committed})
```

```math
E_{deficit} = \max(0,E_{committed}-E_{budget})
```

A_i is the remaining unspent allocation of task i.

The ordinary reasoning budget MUST exclude the protected safety reserve exactly once.

The available budget MUST exclude outstanding task commitments exactly once.

A zero available budget does not necessarily mean all energy has been consumed. Energy may already be committed to admitted tasks.

A positive commitment deficit MUST be detected separately and MUST block new admissions and ordinary execution until commitments are reconciled.

## 5. Conservative Energy Estimation

An implementation MAY derive usable energy from telemetry, battery capacity, and a conservative uncertainty margin.

If a raw usable-energy estimate and an uncertainty margin are provided, the conservative estimate is:

```math
E_{battery} = \max(0,E_{raw}-E_{margin})
```

E_raw MUST be measured before excluding the RBA safety reserve. The uncertainty margin MUST NOT be subtracted again if already included in the supplied estimate.

The safety reserve and the estimation margin serve different purposes and MUST NOT be conflated.

The reference simulation MAY accept battery_energy_mj directly as an already conservative input. Physical energy estimation and margin calibration are outside Phase 1.

## 6. Task Energy Requirement

The estimated task requirement MUST include all applicable energy costs.

```math
E_{req} =
E_{retrieval} +
E_{generation} +
E_{adaptation} +
E_{verification} +
E_{overhead} +
E_{uncertainty}
```

Each term MUST be nonnegative. Nonapplicable terms MAY be zero.

The uncertainty term MUST NOT duplicate a margin already included in an individual cost estimate.

Verification energy MUST be included before admission. The controller MUST NOT assume that verification can be omitted to fit the budget.

## 7. Admission Conditions

A proposed new or additional allocation MAY be accepted only when all of the following conditions hold:

- The system is in an authorized active reasoning mode.
- Safety-critical telemetry is valid.
- No unresolved halt condition exists.
- E_battery exceeds E_reserve.
- E_deficit equals zero.
- E_req does not exceed E_available.
- Task authorization, power, thermal, and minimum verification requirements are satisfied.

```math
0 \le E_{req} \le E_{available}
```

An accepted allocation MUST increase E_committed by E_req without immediately reducing E_battery.

A rejected allocation MUST NOT change any task commitment.

The budget check and reservation update MUST be atomic with respect to competing requests.

## 8. Reservation and Consumption

### 8.1 Reserve

When allocating r mJ to an admitted task:

```math
A_i' = A_i + r
```

E_battery remains unchanged.

### 8.2 Consume

In the reference simulation, when a task consumes c mJ:

```math
0 \le c \le A_i
```

```math
A_i' = A_i-c
```

```math
E_{battery}' = E_{battery}-c
```

The controller MUST prevent ordinary simulated consumption from reducing E_battery below E_reserve.

The operation MUST update the remaining allocation and simulated battery energy exactly once.

Existing task consumption MUST be checked against its own remaining allocation, not the unallocated E_available.

In a telemetry-driven implementation, measured remaining energy replaces the previous energy estimate. Consumption already reflected in telemetry MUST NOT also be subtracted from that estimate.

Before dispatching an additional execution step, the controller MUST check that a conservative bound on the step's energy requirement fits the remaining allocation and current safety constraints. Actual measurement errors require reconciliation and fail-safe handling; estimates alone cannot guarantee physical limits.

### 8.3 Release

When an unused allocation is released:

```math
0 \le r \le A_i
```

```math
A_i' = A_i-r
```

E_battery remains unchanged.

Releasing an allocation MUST NOT be recorded as charging or recovered physical energy.

On COMPLETED or ABORTED, remaining ordinary allocations MUST be released after execution is disabled and known consumption is reconciled. A held task MAY retain an explicitly authorized reservation; otherwise its remaining allocation SHOULD be released.

## 9. Battery and Reserve Changes

Charging, background load, telemetry correction, and safety reserve adjustment may change the available budget independently of task consumption.

After a change, the controller MUST recalculate E_budget, E_available, and E_deficit using the current accounting snapshot.

If E_battery is less than or equal to E_reserve, ordinary reasoning MUST be disabled and the system MUST enter safe halt handling.

If E_deficit is positive while safety energy remains available, ordinary reasoning MUST be suspended until outstanding commitments are reduced or cancelled sufficiently to restore consistency. Affected tasks MAY be held or aborted.

The controller MUST NOT reduce the required reserve merely to make an existing allocation feasible.

Safety operations MAY use protected energy under the applicable safe halt policy. Checkpointing MUST NOT delay emergency cutoff.

## 10. Budget Decision Policy

| Condition | Decision |
| --- | --- |
| Safety-critical telemetry invalid | HALT |
| E_battery <= E_reserve | HALT |
| E_deficit > 0 | Suspend ordinary reasoning and reconcile commitments. |
| Unauthorized task | ABORT |
| Authorized plan fits available resources | ADMIT |
| Original plan exceeds budget but a valid cheaper plan exists | Re-evaluate reduced plan. |
| No feasible plan but future resumption is permitted | HOLD |
| No feasible plan and resumption is not permitted | ABORT |

These are controller decisions, not additional task lifecycle states.

Energy shortage MUST NOT reduce required authorization, validation, or quality criteria.

## 11. Worked Example

All values are expressed in mJ.

| Operation | Battery | Reserve | Committed | Available | Deficit |
| --- | ---: | ---: | ---: | ---: | ---: |
| Initial state | 10000 | 2000 | 0 | 8000 | 0 |
| Reserve 3000 for task A | 10000 | 2000 | 3000 | 5000 | 0 |
| Reserve 2000 for task B | 10000 | 2000 | 5000 | 3000 | 0 |
| Task A consumes 1000 | 9000 | 2000 | 4000 | 3000 | 0 |
| Release task A's remaining 2000 | 9000 | 2000 | 2000 | 5000 | 0 |
| External energy loss of 6000 | 3000 | 2000 | 2000 | 0 | 1000 |
| Suspend task B and release 2000 | 3000 | 2000 | 0 | 1000 | 0 |

Reservation does not consume energy. Ordinary simulated consumption decreases both battery energy and the corresponding unspent allocation. Releasing unused commitments does not recharge the battery.

After external energy loss, the deficit is visible even though the available budget is clamped to zero. Ordinary execution cannot resume solely because the reserve has not yet been reached.

## 12. Budget Invariants

| ID | Requirement |
| --- | --- |
| RBA-BUD-001 | Energy fields MUST be finite, nonnegative, and use the same unit. |
| RBA-BUD-002 | The safety reserve MUST be excluded exactly once. |
| RBA-BUD-003 | Outstanding commitments MUST be excluded exactly once. |
| RBA-BUD-004 | New allocations MUST NOT exceed available energy. |
| RBA-BUD-005 | Ordinary consumption MUST NOT exceed the task's remaining allocation or the protected energy boundary. |
| RBA-BUD-006 | Releasing an allocation MUST NOT increase battery energy. |
| RBA-BUD-007 | Committed energy MUST equal the sum of unspent task allocations. |
| RBA-BUD-008 | A positive commitment deficit MUST block ordinary execution and new admissions until reconciled. |
| RBA-BUD-009 | Verification costs MUST NOT be omitted to gain admission. |
| RBA-BUD-010 | Invalid safety-critical telemetry MUST NOT authorize ordinary reasoning. |

These requirements refine RBA-INV-001, RBA-INV-005, and RBA-INV-007 from the parent specification.

## 13. Validation Scope

Phase 1 MUST validate:

- Energy field types and nonnegative integer values.
- Correct budget and available-energy equations.
- Zero budget when battery energy is at or below the reserve.
- Exact-boundary admission and rejection of excessive requests.
- Detection of outstanding commitment deficits.
- Correct rejection of invalid or inconsistent budget records.

Later phases MUST validate reservation lifecycle, concurrent admission, consumption reconciliation, duplicate-event protection, and integrated halt behavior.

Schema validation alone does not prove arithmetic consistency or runtime safety.

## 14. Limitations

The reference simulation uses simplified energy accounting. It does not model real battery discharge curves, conversion losses, hardware cutoff timing, or measured inference efficiency.

Physical thresholds and uncertainty margins require empirical calibration.

## 15. Conclusion

RBA treats ordinary reasoning energy as a bounded allocation, not an unlimited entitlement.

Protected safety energy remains outside the ordinary reasoning budget.

**Reserve before reasoning. Reconcile after consumption. Never spend safety energy on ordinary reasoning.**
