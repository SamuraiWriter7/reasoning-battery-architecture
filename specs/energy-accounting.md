
# RBA Energy Accounting v0.1

- Target release: v0.1.0
- Status: Draft specification (Phase 4)
- Parent: rba-v0.1.md
- Companion specifications: energy-budget-model.md, task-lifecycle-protocol.md, verification-gate.md, ras-reuse-policy.md, safe-halt-protocol.md, recovery-protocol.md
- Scope: Logical event-based accounting and reference simulation

## 1. Purpose

Phase 3 validates individual task admission, execution, verification, acceptance and disposition using simulated records. Phase 4 MUST extend this to a shared, event-based energy ledger in which multiple tasks compete for finite resources.

The ledger MUST distinguish reservations, physical or simulated consumption, release of commitments, external energy changes, protected safety energy, and reconciliation.

A valid historical ledger is not itself an execution authorization.

## 2. Accounting Boundary and Units

All energy values MUST be nonnegative integers in millijoules (mJ), within a configured finite implementation range. Signed changes MUST use an explicit operation and nonnegative magnitude. Overflow, invalid input, and unknown safety-critical values MUST NOT authorize ordinary execution.

Each ledger instance MUST identify one accounting boundary, one accounting mode, a ledger identifier, and an initial authoritative snapshot.

Phase 4 reference fixtures MUST use SIMULATED accounting. In this mode, accepted consumption events decrement the simulated battery exactly once.

A future telemetry-driven implementation MUST distinguish authoritative remaining-energy observations from accounting consumption. It MUST NOT subtract consumption again when an observation already includes it. A change of accounting mode requires an explicitly validated boundary and is outside the reference implementation.

The ledger MUST NOT infer physical energy from token counts, confidence scores, or SOC without an independently validated conversion.

## 3. State and Derived Values

The authoritative ledger snapshot MUST contain:

| Field | Meaning |
| --- | --- |
| battery_energy_mj | Conservative usable energy remaining before the reserve is excluded. |
| safety_reserve_mj | Remaining protected safety reservation. |
| allocations | Ordinary unspent allocations, each bound to an authorized task instance and attempt. |
| accounting_status | RECONCILED or UNCERTAIN. |
| revision | Monotonic committed ledger revision. |
| safety_epoch | Monotonic safety permission epoch used to invalidate stale ordinary operations. |

The controller MUST derive all of the following from the same snapshot:

```math
E_{budget}=\max(0,E_{battery}-E_{reserve})
```

```math
E_{committed}=\sum_i A_i
```

```math
E_{available}=\max(0,E_{budget}-E_{committed})
```

```math
E_{deficit}=\max(0,E_{committed}-E_{budget})
```

Here A_i is the unspent ordinary allocation for i. Derived values MUST be recomputed and compared with any supplied values; an inconsistent supplied total MUST NOT be trusted.

Ordinary availability is not battery energy. A reservation is not consumption. The deficit is not an ordinary plan shortfall.

If E_battery is less than or equal to E_reserve, ordinary execution MUST be prohibited and safe halt handling MUST take priority, even if E_committed is zero. A deficit greater than zero MUST suspend ordinary execution and new admission even when physical safety does not require a system halt.

## 4. Allocation Identity and Lifecycle

Every ordinary allocation MUST have a unique allocation identifier, a task instance identifier, an execution attempt identifier, an admission commit reference, its current unspent amount, and cumulative grant, consumption, and release counters.

For a single allocation:

```math
A_i=G_i-C_i-R_i\ge 0
```

G_i is total granted energy, C_i is total recorded ordinary consumption and R_i is total released unspent allocation. Counters MUST NOT decrease. Releasing a commitment MUST NOT modify C_i or the task's cumulative consumed energy.

The reference fixture profile allows one ordinary allocation per task attempt and MUST release unused ordinary energy on HOLD, COMPLETED or ABORTED after known consumption is reconciled. Closed allocation identifiers MUST NOT be reused.

A valid additional grant MAY increase an active allocation without resetting its counters. Its proposed cost MUST represent only additional unreserved energy. The existing reservation MUST NOT be counted again.

Explicitly authorized retention during HOLD is permitted by the broader RBA task lifecycle specification, but is excluded from the initial Phase 4 fixture profile. A future retention profile MUST preserve exact allocation identity, validate any readmission binding, and prohibit duplicate reservation.

## 5. Event Model

An ordinary rejected request MUST NOT change the ledger. A rejected request MAY be recorded separately in the decision/audit stream.

Committed ledger events MUST use the following logical operations. Each amount q is a nonnegative integer; transfer operations require q greater than zero.

| Operation | Battery change | Ordinary allocation change | Reserve change |
| --- | ---: | ---: | ---: |
| RESERVE | 0 | +q | 0 |
| CONSUME | -q | -q | 0 |
| RELEASE | 0 | -q | 0 |
| CHARGE | +q | 0 | 0 |
| EXTERNAL_LOSS | -q | 0 | 0 |
| RESERVE_INCREASE | 0 | 0 | +q |
| RESERVE_DECREASE | 0 | 0 | -q |
| SAFETY_CONSUME | -q | 0 | -q |
| MARK_UNCERTAIN | 0 | 0 | 0 |
| RECONCILIATION_CONFIRMED | 0 | 0 | 0 |

Every event MUST preserve nonnegative authoritative balances. A physical or telemetry discrepancy that cannot be represented exactly within these simulated operations MUST enter uncertain accounting; it MUST NOT be clamped to manufacture a valid state.

The reserve is the remaining protected amount, not a second battery. SAFETY_CONSUME reduces both the battery and that reserve exactly once. Optional safety housekeeping MUST also satisfy the specific safety minimum and checkpoint constraints in safe-halt-protocol.md.

Safety reserve changes MUST be separately authorized by a safety policy; decreasing a required reserve merely to make ordinary work affordable is prohibited. Any changed reserve or battery balance MUST trigger recomputation of budget and deficit immediately.

CHARGE, EXTERNAL_LOSS and reserve adjustments are control/accounting observations, not ordinary execution permissions. They do not reset an emergency latch or task retry counters.

For the logical simulation, corrections requiring physical observation replacement or unclassified consumption MUST NOT be represented as arbitrary balance-setting events. Recovery of uncertain state requires evidence and a bounded reconciliation procedure.

## 6. Commit Rules

### 6.1 RESERVE

Before granting a new or additional allocation, the controller MUST establish that:

- The current accounting status is RECONCILED.
- Mandatory halt is absent, the mode is active and compatible, and the current safety epoch permits ordinary work.
- Safety-critical telemetry and task authorization are valid.
- There is no outstanding commitment deficit.
- The task's current plan includes all mandatory verification costs and fits its cumulative limits.
- The amount requested does not exceed current E_available.
- The admission or additional-allocation authorization identifies the same task, attempt and plan.

The grant, ledger revision, and corresponding execution permission MUST be coordinated as one logical commit. Rejected requests do not reserve energy or grant permission.

### 6.2 CONSUME

Before dispatching ordinary work, the controller MUST check its authorized conservative step bound against the current unspent allocation, current safety epoch, mode, authorization, and remaining cumulative limits.

For a known simulated consumption q:

```math
0 < q\le A_i
```

The resulting E_battery MUST NOT be below E_reserve. The event MUST debit both E_battery and A_i once, increase C_i and the task's cumulative ordinary consumption once, and identify the authorized work it accounts for.

Current consumption uses the task's own reservation; it MUST NOT be rejected merely because E_available is zero.

Ordinary work MUST NOT be dispatched after an emergency cutoff or while commitments are unreconciled. If an already-dispatched operation has uncertain actual consumption, permissions MUST remain revoked and accounting MUST be marked UNCERTAIN. Recording a delayed, evidence-backed accounting event MUST NOT be interpreted as permission to dispatch post-halt work.

### 6.3 RELEASE

The released amount MUST NOT exceed A_i. RELEASE MUST reduce that commitment exactly once, without increasing battery energy or reducing previously recorded consumption.

When a task enters a terminal state or HOLD under the reference profile, all remaining ordinary allocation MUST be released once known consumption is reconciled. An unresolved accounting state MAY temporarily prevent final release; it MUST NOT permit further ordinary work or manufacture an accepted result.

### 6.4 Safety and external events

Safety-related events MUST NOT require ordinary reasoning admission. An emergency cutoff MUST NOT wait for ledger availability, a lock, logging, checkpointing, or reconciliation.

A safety consumption report MUST be supported by an authorized safety-operation reference and MUST NOT debit ordinary commitments. Optional checkpoint energy MUST NOT consume protected energy required for mandatory safety functions.

External losses and reserve increases MAY produce a commitment deficit. Such an event MUST be recorded as the changed resource state, not rejected to hide the deficit. Ordinary work MUST be suspended and outstanding commitments reconciled.

## 7. Event Identity, Causal Order and Replay

Each committed event MUST identify at least:

- ledger_id, event_id, sequence and previous_event_ref;
- operation, amount_mj when applicable, and actor/controller reference;
- previous_revision, resulting_revision and safety_epoch;
- task, attempt, allocation, and admission or lifecycle references when applicable;
- a reason and evidence or authorization reference;
- the resulting authoritative snapshot or an exact snapshot reference.

The first committed event MUST bind to the declared initial snapshot. Subsequent events MUST form a contiguous causal sequence for the ledger, with strictly increasing committed revisions.

Wall-clock timestamps are useful for audit but MUST NOT substitute for sequence and revision checks.

An identical retry of an already committed event identifier MUST return the original decision without applying the event again. The same identifier with conflicting semantic content MUST be rejected and the affected trust boundary re-evaluated. A stale previous revision or broken predecessor link MUST NOT create a new grant or authorize consumption.

The reference validator MUST reconstruct a ledger from its initial snapshot and ordered events, independently compute balances, verify claimed snapshots and reject results inconsistent with replay.

A content digest MAY bind event content. A digest or a contiguous sequence alone MUST NOT be treated as proof of actor identity, trusted storage, or tamper resistance.

## 8. Competing Admissions and Safety Epoch

Competing allocations MUST be serialized or committed using an atomic compare-and-set against the same authoritative ledger revision.

For a given snapshot, two individually affordable requests MAY be jointly unaffordable. At most the grants that fit the resulting shared budget may commit. The second request MUST re-evaluate the current revision and remaining available energy.

Ordinary operations MUST be bound to the current safety epoch. The safety subsystem MUST revoke ordinary permission and invalidate prior epochs immediately when a mandatory halt condition occurs.

No ordinary reservation, dispatch or new acceptance may commit using a stale safety epoch. A successful verification record MUST NOT override this guard.

The reference simulation uses sequential events and explicit stale-revision and stale-epoch fixtures. Passing those fixtures does not demonstrate physical atomicity, crash-safe transactions, or real concurrent dispatch safety.

## 9. Deficit and Reconciliation

When E_deficit > 0, the controller MUST:

1. Suspend ordinary dispatch, verification, acceptance, and new admission.
2. Preserve the safety reserve and the actual changed battery balance.
3. Reconcile known consumption and suspend, hold, or abort affected tasks according to authorization and safety policy.
4. Release or otherwise resolve outstanding commitments until E_deficit equals zero.
5. Re-evaluate current safety, mode, authorization and task allocation before any ordinary work is permitted.

A commitment deficit alone MUST NOT be confused with a mandatory system halt. If a mandatory halt condition exists, SLEEP_HALT and the emergency procedure take priority.

If any authoritative balance, consumption result, or persisted event state is uncertain, the ledger MUST enter UNCERTAIN. The controller MUST prohibit ordinary operations until reconciliation confirms current, trusted state. The accounting status MUST NOT be cleared by charging, a new task, a retry, a reset of a counter, or a declaration by the reasoning model.

RECONCILIATION_CONFIRMED MUST reference valid evidence and establish complete known consumption, no unresolved discrepancy, no commitment deficit, and consistent current snapshots. It MUST NOT itself authorize task resumption or clear a safety latch. If reconciliation is impossible, the system MUST remain fail-closed.

No operation may silently overwrite committed historical records. Evidence-backed corrections must be represented by explicit events and retained audit references. Unsupported physical-observation corrections are out of scope for the initial simulation.

## 10. Cross-State Accounting

| Lifecycle or system operation | Accounting requirement |
| --- | --- |
| PENDING to EXECUTING | Current preflight, grant, admission commit and valid ordinary permission. |
| EXECUTING to VERIFYING | Same valid allocation; sufficient remaining mandatory verification budget. |
| VERIFYING to COMPLETED | Exact current PASSED result, successful acceptance commit, current safety and budget guards; reconcile and release remaining allocation. |
| EXECUTING or VERIFYING to HOLD | Stop ordinary work; reconcile and release remaining allocation under the reference profile. |
| Any nonterminal task to ABORTED | No further ordinary permission; reconcile and release remaining allocation. |
| Mandatory system halt | Revoke ordinary permission first; reconcile affected tasks without waiting to halt. |
| HOLD to PENDING | Authorized revalidation only; no grant or ordinary permission from this transition itself. |
| Recovery success | System may enter ECO_REUSE; each affected task still requires fresh admission. |

The ledger MUST bind acceptance, lifecycle and resource records to their exact task and attempt, including the candidate and current verification evidence when required. Record existence or a historical PASS MUST NOT substitute for a successful commit.

Cumulative task limits MUST survive allocation closure, HOLD, recovery and new attempts. A retry may use remaining limits only. Terminal states MUST NOT be reopened.

## 11. Worked Shared-Budget Example

All values are mJ. The safety reserve remains 200 throughout.

| Operation | Battery | Ordinary budget | Task A unspent | Task B unspent | Committed | Available | Deficit |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Initial | 1000 | 800 | 0 | 0 | 0 | 800 | 0 |
| Reserve A 500 | 1000 | 800 | 500 | 0 | 500 | 300 | 0 |
| Reject B request 400 | 1000 | 800 | 500 | 0 | 500 | 300 | 0 |
| Reserve revised B 300 | 1000 | 800 | 500 | 300 | 800 | 0 | 0 |
| A consumes 100 | 900 | 700 | 400 | 300 | 700 | 0 | 0 |
| External loss 250 | 650 | 450 | 400 | 300 | 700 | 0 | 250 |
| Suspend B, release 300 | 650 | 450 | 400 | 0 | 400 | 50 | 0 |
| Revalidate A; consume 150 | 500 | 300 | 250 | 0 | 250 | 50 | 0 |
| Reconcile A, release 250 | 500 | 300 | 0 | 0 | 0 | 300 | 0 |

The rejected B request does not create a ledger event that changes balances. A's consumption when available energy is zero is valid because it spends its existing reservation. The external loss produces a deficit and blocks dispatch. Releasing B's remaining allocation resolves the deficit without charging the battery. The final release is not an acceptance claim; completion would separately require the verification gate.

## 12. Normative Invariants

| ID | Requirement |
| --- | --- |
| RBA-ACC-001 | All energy amounts use nonnegative integer mJ and one accounting boundary. |
| RBA-ACC-002 | Budget, availability, commitments and deficit MUST be independently derivable and consistent. |
| RBA-ACC-003 | Ordinary work MUST NOT consume protected safety energy. |
| RBA-ACC-004 | RESERVE MUST NOT debit battery energy; RELEASE MUST NOT credit it. |
| RBA-ACC-005 | CONSUME MUST debit battery and the exact allocation once and preserve cumulative consumption. |
| RBA-ACC-006 | An accepted grant MUST be affordable at its committed revision. |
| RBA-ACC-007 | Event replay MUST NOT double-apply an identical committed event or accept conflicting/stale events. |
| RBA-ACC-008 | A positive deficit or uncertain accounting MUST block ordinary dispatch, admission and acceptance. |
| RBA-ACC-009 | Mandatory halt MUST override ledger operations and ordinary execution without waiting for accounting. |
| RBA-ACC-010 | Closing or releasing allocations, charging and recovery MUST NOT reset cumulative task limits. |
| RBA-ACC-011 | Ordinary operations and acceptance MUST reject stale safety epochs or invalid lifecycle bindings. |
| RBA-ACC-012 | Reconciliation MUST NOT manufacture energy, clear safety latches, or automatically resume tasks. |

## 13. Phase 4 Validation Targets

The following must be executable against the eventual reference ledger and its event schema, not just asserted by a supplied expected outcome.

1. Replay the shared-budget example and independently derive every balance.
2. Reject two competing grants that would exceed a shared budget.
3. Allow valid consumption against an existing allocation when unallocated energy is zero.
4. Reject overconsumption, overrelease, negative values and incorrect claimed snapshots.
5. Distinguish ordinary consumption, safety consumption, charging, external loss and reserve adjustment.
6. Detect deficits and prohibit admission, dispatch and acceptance before reconciliation.
7. Verify that release does not recharge the battery.
8. Reject stale revisions, stale safety epochs, broken predecessor links and conflicting duplicate identifiers.
9. Confirm idempotent replay of an identical committed event without double application.
10. Simulate emergency halt before acceptance or allocation commit; reject any later ordinary dispatch.
11. Block ordinary work on uncertain accounting and reject unauthorized reconciliation.
12. Preserve cumulative limits over HOLD, release, readmission and retry.
13. Integrate cross-state invariants with Phase 1, Phase 2 and Phase 3 validation; preserve existing CI jobs.

## 14. Scope and Limitations

This specification defines a logical accounting contract and simulation profile. It does not establish an actual database transaction protocol, cryptographic ledger authenticity, physical energy measurement, cutoff latency or real concurrent admission safety.

Phase 4 MUST NOT claim implementation conformance until its machine-readable schemas, replay validator, positive and negative scenarios, and cross-state CI tests have completed. Real hardware, live RAS, and external authorization and telemetry integrations require independent validation.

**Reserve before reasoning. Consume once. Release without recharging. Reconcile before resuming.**
