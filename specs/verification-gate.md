# RBA Verification Gate v0.1

- Target release: v0.1.0
- Status: Draft specification (Phase 3)
- Parent specification: rba-v0.1.md
- Companion specifications: task-lifecycle-protocol.md, ras-reuse-policy.md, energy-budget-model.md, mode-transition-protocol.md

## 1. Purpose

The Verification Gate determines whether a candidate reasoning result satisfies the current task's mandatory acceptance requirements.

Low energy MAY restrict execution strategies, but MUST NOT weaken mandatory safety, authorization, validity, or quality criteria.

A candidate result is not an accepted result. Prior asset verification is not current task acceptance.

## 2. Gate Boundaries

| Gate | Purpose | Lifecycle boundary |
| --- | --- | --- |
| Preflight gate | Establish that mandatory verification is defined, feasible, and included in the proposed allocation. | PENDING before admission |
| Result verification gate | Evaluate the exact candidate against current acceptance criteria. | VERIFYING |
| Acceptance gate | Recheck current conditions and commit the accepted result. | VERIFYING to COMPLETED |

Passing preflight MUST NOT establish that a result has passed verification, or that the task has been admitted.

The Phase 2 verification_plan_valid flag is a simulated preflight input only. It MUST NOT be interpreted as result verification evidence.

## 3. Acceptance Criteria

Before admission, each task MUST have an identifiable, versioned acceptance specification derived from authorized intent and applicable policy.

Each mandatory criterion MUST define its identifier, scope, required evidence, evaluation rule, and acceptance condition.

The applicable criteria MUST include:

- Task authorization and applicable disclosure constraints.
- Result relevance and satisfaction of mandatory task requirements.
- Required integrity, provenance, and validity checks.
- Required safety and quality checks for the task's domain.
- Any additional mandatory evidence required by the selected execution strategy.

A criterion MAY be classified as optional only by the authorized acceptance specification and applicable policy, not because the system lacks energy.

An unknown mandatory criterion or missing mandatory acceptance rule MUST block admission.

Mandatory criteria MUST NOT be waived, downgraded, or replaced by a weaker criterion merely to permit execution in a lower operating mode.

Any authorized change to the acceptance specification MUST trigger fresh admission and verification under the new specification. It MUST NOT implicitly validate an existing candidate.

## 4. Verification Plan and Budget

The preflight gate MUST establish a bounded verification plan that can evaluate every mandatory criterion.

All applicable verification costs, including evidence retrieval, evaluation, and final acceptance checks, MUST be included in the conservative energy requirement.

For a new allocation:

```math
0 \le E_{req} \le E_{available}
```

For verification under an existing allocation:

```math
0 \le E_{verification,remaining} \le A_i
```

A_i is the task's current unspent allocation. E_verification,remaining is the conservative estimate for all outstanding mandatory verification and acceptance operations.

The applicable power, thermal, time, and safety limits MUST also be satisfied. Previously consumed energy and existing reservations MUST NOT be charged or reserved twice.

If mandatory verification cannot be completed within the remaining authorized allocation, the controller MUST suspend the affected operation. A compliant additional allocation or readmission MAY be considered within the task's cumulative limits.

The verification allocation MUST NOT be omitted to make a proposed plan affordable.

## 5. Candidate and Evidence Binding

Verification MUST bind to the exact candidate result, task instance, acceptance specification version, and applicable execution attempt.

A new or modified candidate MUST NOT inherit an earlier candidate's acceptance outcome.

Each verification evidence record MUST identify:

- Criterion identifier and evaluation outcome.
- Task instance and execution attempt.
- Exact candidate identifier, immutable version, or content digest.
- Acceptance specification identifier and version.
-
