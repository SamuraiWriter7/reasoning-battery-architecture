# RBA RAS Reuse Policy v0.1

- Target release: v0.1.0
- Status: Draft specification (Phase 3)
- Parent specification: rba-v0.1.md
- Companion specifications: energy-budget-model.md, mode-transition-protocol.md

## 1. Purpose

RBA SHOULD prefer applicable, authorized, currently verified reasoning assets over unnecessary recomputation when reuse meets the same task requirements at lower estimated energy cost.

RAS (Reasoning Asset Store) manages reasoning assets. RBA controls whether, when, and within what resource limits an asset may be used.

Reuse is an execution strategy, not a permission to bypass reasoning admission, safety requirements, or result verification.

## 2. Responsibility Boundary

| RAS responsibility | RBA responsibility |
| --- | --- |
| Asset identity and version | Task admission |
| Provenance and verification evidence | Current applicability assessment |
| Asset lifecycle and validity status | Energy allocation and mode compatibility |
| Access and reuse policy evidence | Effective authorization for the current task |
| Invalidation and revocation information | Runtime interruption and result acceptance |

RBA MUST NOT alter RAS verification or lifecycle status merely to make an asset eligible for reuse.

The reference implementation MAY use simulated RAS evidence. It MUST NOT represent simulated evidence as authentication against a live RAS service.

## 3. Reuse Eligibility

Before using an asset, RBA MUST establish all of the following:

1. The asset has an identifiable, immutable version or content digest.
2. Its lifecycle status permits operational reuse.
3. Trusted verification evidence covers that exact asset version.
4. The evidence, asset, and relevant dependencies remain valid and are not revoked, expired, or superseded in a manner that prohibits reuse.
5. The current task is authorized to retrieve, use, adapt, and disclose the relevant content as applicable.
6. The asset's scope, assumptions, and context apply to the current task.
7. The proposed reuse plan satisfies the task's minimum verification and quality requirements.
8. The current operating mode, power, thermal, and energy limits permit the plan.

Missing, unknown, stale, or contradictory evidence MUST NOT be treated as successful verification.

An asset's historical VERIFIED status alone is insufficient. An ACTIVE asset MUST still pass the current eligibility checks.

## 4. Execution Strategies

| Strategy | Definition |
| --- | --- |
| DIRECT_REUSE | Use an eligible asset without substantive modification. |
| ADAPTED_REUSE | Use an eligible asset with bounded adaptation and verification of the resulting output. |
| LIGHTWEIGHT_REASONING | Perform bounded new reasoning within the permitted mode. |
| NEW_REASONING | Perform new reasoning within applicable task and mode limits. |

These strategy names are Phase 3 logical classifications, not task lifecycle states or admission decisions.

| Operating state | Permitted strategies, subject to admission |
| --- | --- |
| HIGH_POWER | All compatible strategies |
| NORMAL | Reuse and standard or lightweight reasoning |
| ECO_REUSE | Eligible reuse and bounded lightweight reasoning, including bounded adaptation |
| BOOT_CHECK | No ordinary task reasoning |
| RECOVERY_CHECK | No ordinary task reasoning |
| SLEEP_HALT | No ordinary task reasoning |

A strategy MUST satisfy the actual resource and capability constraints of the selected mode. Labeling expensive reasoning as reuse MUST NOT circumvent those constraints.

## 5. Energy Cost

Reuse is not free. All quantities below are nonnegative integer energy estimates in mJ.

```math
E_{reuse} =
E_{retrieval} +
E_{adaptation} +
E_{verification} +
E_{overhead} +
E_{uncertainty}
```

Any additional generation required by the proposed plan MUST also be included according to energy-budget-model.md.

The uncertainty margin MUST NOT duplicate margins already included in individual estimates.

The complete plan MUST fit the applicable available budget and MUST include final result verification.

```math
0 \le E_{req} \le E_{available}
```

Candidate discovery, metadata retrieval, and eligibility checks that consume ordinary reasoning resources MUST be bounded and authorized before execution. They MAY use a separately admitted discovery allocation or a bounded allocation within the task's plan.

Energy already consumed during discovery MUST NOT be charged again as future estimated consumption. An outstanding allocation MUST NOT be reserved twice when selecting or replacing a plan.

## 6. Plan Selection

The controller MUST evaluate system safety and task authorization first.

For each permitted candidate plan, the controller MUST establish applicability, resource feasibility, and the ability to satisfy the same minimum quality requirements.

When eligible plans satisfy the task equally, RBA SHOULD prefer the plan with lower conservative remaining energy requirements.

Reuse MUST NOT be selected solely because an asset exists. New reasoning MAY be selected when reuse is invalid, inapplicable, more costly, or otherwise unsuitable.

Plan evaluation MUST be bounded by finite candidate, time, retry, and energy limits.

## 7. Admission Decisions

| Condition | Decision |
| --- | --- |
| Mandatory system halt condition | HALT |
| Task authorization denied | ABORT |
| Valid and affordable plan, with allocation granted | ADMIT |
| Candidate asset ineligible | Reject candidate; evaluate authorized alternatives within bounds |
| No feasible plan, but later resumption is permitted | HOLD |
| No feasible plan and resumption is not permitted | ABORT |

A candidate rejection is not itself a system halt or a task lifecycle transition.

An ADMIT decision MUST NOT be emitted for a plan whose required allocation has not been granted.

HOLD MUST NOT trigger unlimited polling, retrieval, retries, or automatic execution.

## 8. Verification and Invalidation

Prior asset verification does not establish acceptance of the current task result.

DIRECT_REUSE MUST verify current applicability, integrity, authorization, and the task-specific acceptance criteria.

ADAPTED_REUSE MUST verify the adapted result. Verification of the source asset MUST NOT automatically transfer to modified content.

If validity or authorization changes before execution or result acceptance, the affected action MUST stop. The task MUST be re-evaluated, held, or aborted according to its current authorization and resource constraints.

A failure of mandatory result verification MUST NOT produce COMPLETED.

## 9. Halt and Recovery

A mandatory safety halt MUST override discovery, retrieval, reuse, adaptation, and verification without waiting for them to complete.

The controller MUST revoke ordinary execution permission according to safe-halt-protocol.md.

Recovery MUST NOT automatically restore permission to use a previously selected asset. Before a held task resumes, its current authorization, asset version, validity, applicability, and energy allocation MUST be revalidated.

## 10. Minimum Reuse Record

An admitted reuse plan MUST retain sufficient evidence to reconstruct its decision:

- Task identifier.
- Selected strategy and operating mode.
- Asset identifiers and exact versions or digests.
- Verification, validity, applicability, and authorization evidence references.
- Planned energy requirement and allocation reference.
- Final verification outcome when available.
- Rejection, hold, or abort reason when applicable.

This is a logical record contract. Its machine-readable representation is defined separately.

## 11. Invariants

| ID | Requirement |
| --- | --- |
| RBA-REUSE-001 | Reuse MUST NOT bypass safety or task admission. |
| RBA-REUSE-002 | Unverified, unauthorized, invalid, or inapplicable assets MUST NOT be used as eligible verified assets. |
| RBA-REUSE-003 | Reuse MUST include applicable retrieval, adaptation, and verification costs. |
| RBA-REUSE-004 | Minimum task quality and verification criteria MUST NOT decrease due to energy shortage. |
| RBA-REUSE-005 | Reuse, discovery, and retries MUST remain bounded. |
| RBA-REUSE-006 | Source verification MUST NOT automatically verify modified outputs. |
| RBA-REUSE-007 | Halt and recovery MUST NOT bypass current authorization and revalidation. |
| RBA-REUSE-008 | Asset rejection alone MUST NOT require a system-wide halt. |

## 12. Phase 3 Validation Targets

- Eligible verified asset reuse in ECO_REUSE.
- Rejection of missing, expired, revoked, unauthorized, or context-incompatible evidence.
- Rejection of asset version mismatch.
- Adapted output requiring independent result acceptance.
- Affordable lightweight fallback after candidate rejection.
- HOLD when no compliant plan fits the budget.
- ABORT when task authorization is denied.
- Mandatory halt overriding reuse.
- Revalidation before task readmission.
- Bounded discovery and retry behavior.

Phase 3 validates these rules using logical test data. Full energy-event accounting and cross-task reconciliation are Phase 4 concerns.

## 13. Limitations

This policy does not establish a live RAS API, cryptographic trust infrastructure, or measured energy savings.

The reference simulation uses explicit evidence inputs and conservative estimated energy costs. Production integration MUST validate evidence authenticity, time validity, access control, concurrency, and actual resource consumption independently.

**Reuse reasoning assets without reusing expired trust.**
