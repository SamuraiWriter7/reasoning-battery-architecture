#!/usr/bin/env python3
"""RBA v0.1.0 Phase 3: validate six recorded simulation scenarios.

Usage: python scripts/validate_phase3.py [--root REPOSITORY]
Requires Python 3.10+ and jsonschema. The default run includes mutation tests.
No network, live RAS, model inference, or hardware safety certification.
This validates recorded fixtures, not an implementation of the RBA controller.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys

try:
    from jsonschema import Draft202012Validator, FormatChecker
except ImportError:
    sys.exit("[FAIL] Missing dependency: install jsonschema with pip.")

SCHEMAS = {
    "schemas/ras-reuse-record.schema.json": {"ASSET_ELIGIBILITY", "PLAN_DECISION", "RESULT_LINK"},
    "schemas/verification-record.schema.json": {"PREFLIGHT", "RESULT_VERIFICATION", "ACCEPTANCE"},
    "schemas/task-lifecycle-record.schema.json": {"LIFECYCLE"},
}
# Independent expected outcomes: fixture expectations cannot redefine these.
CASES = {
    "ras-direct-reuse.json": ("COMPLETED", "DIRECT_REUSE", "PASSED", "COMMITTED", "ECO_REUSE"),
    "ras-adapted-reuse.json": ("COMPLETED", "ADAPTED_REUSE", "PASSED", "COMMITTED", "ECO_REUSE"),
    "ras-reuse-rejected.json": ("ABORTED", None, "NOT_STARTED", "NOT_COMMITTED", "ECO_REUSE"),
    "insufficient-energy-hold.json": ("HOLD", None, "NOT_STARTED", "NOT_COMMITTED", "ECO_REUSE"),
    "verification-failed.json": ("ABORTED", "ADAPTED_REUSE", "FAILED", "REJECTED", "ECO_REUSE"),
    "emergency-interruption.json": ("HOLD", "DIRECT_REUSE", "PASSED", "REJECTED", "SLEEP_HALT"),
}
COST_KEYS = ("retrieval_mj", "adaptation_mj", "generation_mj", "verification_mj",
             "overhead_mj", "uncertainty_mj", "discovery_remaining_mj")
COUNTERS = (("attempts_used", "max_attempts"), ("energy_consumed_mj", "max_energy_mj"),
            ("elapsed_ms", "max_elapsed_ms"))


class ValidationFailure(Exception):
    """A fixture violates a structural or semantic requirement."""


def require(ok, message):
    # Do not use assert: python -O must not disable validation.
    if not ok:
        raise ValidationFailure(message)


def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def invalid_constant(value):
    raise ValidationFailure(f"non-finite JSON constant: {value}")


def load_json(path):
    require(path.is_file() and path.stat().st_size > 0, f"missing or empty file: {path}")
    with path.open(encoding="utf-8") as stream:
        return json.load(stream, object_pairs_hook=pairs, parse_constant=invalid_constant)


def time_of(value):
    require(isinstance(value, str), "timestamp must be a string")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00").replace("z", "+00:00"))
    require(dt.tzinfo is not None, f"timestamp lacks timezone: {value}")
    return dt


def nonnegative(value, label):
    require(type(value) is int and value >= 0, f"invalid nonnegative integer: {label}")
    return value


def unique_by(records, key):
    mapped = {}
    for r in records:
        value = r[key]
        require(isinstance(value, str) and bool(value.strip()) and value not in mapped,
                f"missing/duplicate {key}: {value}")
        mapped[value] = r
    return mapped


def identity(obj):
    return {key: obj[key] for key in ("id", "version")}


def candidate_identity(obj):
    return {key: obj[key] for key in ("candidate_id", "immutable_version", "content_digest")
            if key in obj}


def content_digest(obj):
    require(obj["content_encoding"] == "UTF-8" and isinstance(obj["content"], str),
            "fixture content must be UTF-8 text")
    actual = "sha256:" + hashlib.sha256(obj["content"].encode("utf-8")).hexdigest()
    require(actual == obj["content_digest"], "content SHA-256 mismatch")
    return actual


def validators(root):
    result = {}
    for relative in SCHEMAS:
        schema = load_json(root / relative)
        Draft202012Validator.check_schema(schema)
        result[relative] = Draft202012Validator(schema, format_checker=FormatChecker())
    return result


def validate_record_entries(d, schema_validators):
    entries = d["records"]
    require(isinstance(entries, list) and entries, "empty record stream")
    records = []
    streams = defaultdict(list)
    groups = defaultdict(list)
    for entry in entries:
        schema_path = entry["schema"]
        require(schema_path in SCHEMAS, f"unexpected schema reference: {schema_path}")
        record = entry["record"]
        kind = record.get("record_type", "LIFECYCLE")
        require(kind in SCHEMAS[schema_path], f"record/schema type mismatch: {kind}")
        errors = sorted(schema_validators[schema_path].iter_errors(record),
                        key=lambda e: str(list(e.absolute_path)))
        if errors:
            error = errors[0]
            raise ValidationFailure(f"{record.get('record_id')}: schema: {error.message}")
        time_of(record["recorded_at"])
        records.append(record)
        streams[schema_path].append(record)
        if "atomic_group" in entry:
            groups[entry["atomic_group"]].append(record)
    by_id = unique_by(records, "record_id")
    require(set(streams) == set(SCHEMAS), "missing required record stream")
    for stream in streams.values():
        for idx, rec in enumerate(stream):
            require(rec["sequence"] == idx + 1, "noncontiguous per-stream sequence")
            require(rec.get("previous_record_ref") == (stream[idx - 1]["record_id"] if idx else None),
                    "previous record reference mismatch")
    for group, members in groups.items():
        require(len(members) == 2, f"atomic pair not exactly two records: {group}")
        require(time_of(members[0]["recorded_at"]) == time_of(members[1]["recorded_at"]),
                f"atomic pair timestamps differ: {group}")
    for prev, curr in zip(records, records[1:]):
        require(time_of(prev["recorded_at"]) <= time_of(curr["recorded_at"]),
                "causal record order moves backward")
        for used, maximum in COUNTERS:
            require(prev["limits"][used] <= curr["limits"][used], f"counter reset: {used}")
            require(prev["limits"][maximum] == curr["limits"][maximum], f"limit changed: {maximum}")
    return records, by_id, groups


def bind_common(d, records):
    task = d["task"]
    trust = identity(d["fixture_context"]["trust_policy"])
    require(task["initial_state"] == "PENDING" and d["evidence_mode"] == "SIMULATED",
            "unsupported scenario initial state or evidence mode")
    require(task["authorization"]["status"] == "AUTHORIZED", "task authorization not current")
    for r in records:
        require(r["task_id"] == task["task_id"] and r["attempt_id"] == task["attempt_id"],
                "task/attempt binding mismatch")
        require(r["authorization_ref"] == task["authorization"]["id"] and
                time_of(r["recorded_at"]) < time_of(task["authorization"]["valid_until"]),
                "authorization reference or validity mismatch")
        require(r["acceptance_spec"] == identity(task["acceptance_spec"]), "acceptance version mismatch")
        require(r["evidence_mode"] == "SIMULATED", "non-simulation record in fixture")
        if "trust_policy" in r:
            require(r["trust_policy"] == trust, "trust policy version mismatch")
        require(r["limits"]["limits_ref"] == d["fixture_context"]["limits_ref"], "limit reference mismatch")
        for used, maximum in COUNTERS:
            require(nonnegative(r["limits"][used], used) <= nonnegative(r["limits"][maximum], maximum),
                    f"cumulative limit exceeded: {used}")


def check_energy(d, records, by_id, plan, pre, admitted):
    trace = d["energy_trace"]
    require(isinstance(trace, list) and trace, "missing budget trace")
    snapshots = unique_by(trace, "snapshot_id")
    first = trace[0]
    require(first["operation"] == "INITIAL" and first["amount_mj"] == 0 and
            first["committed_energy_mj"] == 0, "invalid initial budget")
    total = Counter()
    components = Counter()
    referenced = set()
    for idx, s in enumerate(trace):
        for key in ("amount_mj", "battery_energy_mj", "safety_reserve_mj", "reasoning_budget_mj",
                    "task_unspent_allocation_mj", "committed_energy_mj", "available_energy_mj",
                    "commitment_deficit_mj"):
            nonnegative(s[key], key)
        battery, reserve, commitment = (s[k] for k in ("battery_energy_mj", "safety_reserve_mj",
                                                        "committed_energy_mj"))
        budget = max(0, battery - reserve)
        require(reserve == first["safety_reserve_mj"] and battery >= reserve,
                "protected reserve changed/spent")
        require(s["reasoning_budget_mj"] == budget and s["task_unspent_allocation_mj"] == commitment and
                s["available_energy_mj"] == max(0, budget - commitment) and
                s["commitment_deficit_mj"] == max(0, commitment - budget) == 0,
                "budget accounting equation violated")
        op, amount = s["operation"], s["amount_mj"]
        if idx:
            before = trace[idx - 1]
            db = battery - before["battery_energy_mj"]
            dc = commitment - before["committed_energy_mj"]
            if op == "RESERVE":
                require(db == 0 and dc == amount <= before["available_energy_mj"], "invalid reserve")
            elif op == "CONSUME":
                require(db == dc == -amount and amount <= before["task_unspent_allocation_mj"],
                        "invalid consumption or overspend")
                detail = s["operation_details"]
                require(sum(nonnegative(v, k) for k, v in detail.items()) == amount,
                        "consumption components do not sum")
                require(set(detail) <= set(COST_KEYS) | {"acceptance_checks_mj"}, "unknown cost component")
                components.update(detail)
            elif op == "RELEASE":
                require(db == 0 and dc == -amount and amount <= before["task_unspent_allocation_mj"],
                        "release incorrectly changes battery or exceeds allocation")
            else:
                raise ValidationFailure(f"unsupported energy operation: {op}")
        total[op] += amount
        refs = s["record_refs"]
        require(refs and len(refs) == len(set(refs)), "missing/duplicate snapshot references")
        for ref in refs:
            require(ref in by_id and ref not in referenced, "unknown or repeated budget record reference")
            referenced.add(ref)
            require(by_id[ref]["limits"]["energy_consumed_mj"] == total["CONSUME"],
                    f"record and trace consumption differ: {ref}")
    require(referenced == set(by_id), "budget trace does not cover all records")
    require(pre["available_energy_mj"] == first["available_energy_mj"], "preflight budget snapshot mismatch")
    if "energy_plan" in plan:
        ep = plan["energy_plan"]
        require(sum(nonnegative(ep[k], k) for k in COST_KEYS) == ep["planned_total_requirement_mj"] ==
                pre["planned_total_requirement_mj"], "planned energy component mismatch")
        require(ep["verification_mj"] == pre["planned_verification_mj"] and
                ep["available_energy_mj"] == first["available_energy_mj"] and
                ep["budget_snapshot_ref"] == first["snapshot_id"] and
                ep["verification_plan_ref"] == d["fixture_context"]["verification_plan_ref"],
                "plan/preflight budget or verification reference mismatch")
        for key in COST_KEYS:
            consumed = components[key] + (components["acceptance_checks_mj"] if key == "verification_mj" else 0)
            # Actual costs must fit the total grant; this fixture also bounds each modeled component.
            require(consumed <= ep[key], f"cost component exceeds conservative plan: {key}")
    require(trace[-1]["committed_energy_mj"] == 0, "unreleased allocation at final disposition")
    if admitted:
        grant = plan["allocation_grant"]
        require(total["RESERVE"] == grant["unspent_allocation_mj"] == pre["planned_total_requirement_mj"] <=
                first["available_energy_mj"], "grant exceeds available funds or differs from plan")
        require([s["operation"] for s in trace].count("RESERVE") == 1 and
                [s["operation"] for s in trace].count("RELEASE") == 1, "missing or duplicate grant/release")
        s = snapshots[grant["budget_snapshot_ref"]]
        require(s["operation"] == "RESERVE" and s["amount_mj"] == grant["unspent_allocation_mj"] and
                grant["grant_record_ref"] == d["fixture_context"]["allocation_grant_ref"],
                "allocation grant binding mismatch")
    else:
        require(len(trace) == 1 and total["RESERVE"] == total["CONSUME"] == total["RELEASE"] == 0,
                "non-admitted task changes ordinary budget")
    for rec in records:
        a = rec.get("allocation")
        if a and "budget_snapshot_ref" in a:
            s = snapshots[a["budget_snapshot_ref"]]
            require(a["unspent_allocation_mj"] == s["task_unspent_allocation_mj"] and
                    a["verification_remaining_required_mj"] <= a["unspent_allocation_mj"] and
                    a["verification_consumed_mj"] <= pre["planned_verification_mj"],
                    "verification allocation exceeds budget or snapshot mismatch")
    return total, components


def check_asset(d, elig, evidence, filename):
    asset = d["fixture_asset"]
    content_digest(asset)
    require(elig["asset"] == {**identity(asset), "content_digest": asset["content_digest"]},
            "source identity binding mismatch")
    require(asset["lifecycle_status"] == elig["asset_lifecycle_status"] == "ACTIVE",
            "fixture source state mismatch")
    require(time_of(elig["recorded_at"]) < time_of(asset["valid_until"]), "source asset expired")
    require(elig["plan_context_ref"] == d["fixture_context"]["plan_context_ref"], "plan context mismatch")
    for check in elig["checks"].values():
        for ref in check["evidence_refs"]:
            e = evidence[ref]
            require(e["subject"] == identity(asset) and e["outcome"] == check["outcome"] and
                    time_of(elig["recorded_at"]) < time_of(e["valid_until"]), "asset assessment evidence mismatch")
    failed = {k for k, c in elig["checks"].items() if c["outcome"] != "PASSED"}
    if filename == "ras-reuse-rejected.json":
        require({"current_verification", "access_authorization"} <= failed, "rejection blockers absent")
        prior, auth = asset["prior_source_verification"], asset["reuse_authorization"]
        require(prior["asset_ref"] == auth["asset_ref"] == identity(asset) and
                prior["historical_outcome"] == "PASSED" and prior["current_status"] == "EXPIRED" and
                time_of(prior["expires_at"]) < time_of(elig["recorded_at"]) and
                auth["current_status"] == "REVOKED" and time_of(auth["revoked_at"]) <= time_of(elig["recorded_at"]),
                "expired/revoked source status not supported by fixture")
    elif filename == "insufficient-energy-hold.json":
        require(failed == {"resource_compatibility"}, "budget-only scenario has other failed source checks")
        prior, auth = asset["prior_source_verification"], asset["reuse_authorization"]
        require(prior["asset_ref"] == auth["asset_ref"] == identity(asset) and
                prior["current_status"] == "VALID" and prior["historical_outcome"] == "PASSED" and
                time_of(prior["verified_at"]) <= time_of(elig["recorded_at"]) < time_of(prior["expires_at"]) and
                auth["current_status"] == "AUTHORIZED" and
                time_of(elig["recorded_at"]) < time_of(auth["valid_until"]),
                "budget-only fixture has invalid source trust or authorization")
    else:
        require(not failed and elig["eligibility_status"] == "ELIGIBLE", "admitted source not eligible")
    if "prior_source_verification" in asset:
        for key, target in (("current_verification", asset["prior_source_verification"]["evidence_ref"]),
                            ("access_authorization", asset["reuse_authorization"]["authorization_ref"])):
            require(any(evidence[ref].get("observed_subject_ref") == target
                        for ref in elig["checks"][key]["evidence_refs"]), "source status observation reference mismatch")
    return asset


def check_result(d, verify, accept, evidence, asset, criteria):
    candidate = d["fixture_candidate"]
    actual = content_digest(candidate)
    binding = candidate_identity(candidate)
    require(verify["candidate"] == accept["candidate"] == binding, "candidate identity mismatch")
    require(verify["source_asset_refs"] == [identity(asset)], "source version mismatch")
    if verify["strategy"] == "DIRECT_REUSE":
        require(actual == asset["content_digest"] and candidate["content"] == asset["content"],
                "direct reuse changed content")
    else:
        a = d["adaptation"]
        require(actual != asset["content_digest"] and a["source_asset_ref"] == identity(asset) and
                a["source_content_digest"] == asset["content_digest"] and a["candidate"] == binding and
                a["source_mutated"] is False and a["source_verification_inherited_as_result_acceptance"] is False,
                "adaptation lineage or separation invalid")
    results = unique_by(verify["mandatory_results"], "criterion_id")
    require(set(results) == set(criteria), "mandatory criterion coverage mismatch")
    trust = d["fixture_context"]["trust_policy"]
    seen = set()
    for cid, c in results.items():
        require(c["criterion_ref"] == criteria[cid]["criterion_ref"], "criterion reference mismatch")
        for e in c["evidence"]:
            require(e["evidence_id"] not in seen, "duplicate result evidence ID")
            seen.add(e["evidence_id"])
            fixture = evidence[e["evidence_ref"]]
            require(e["task_id"] == verify["task_id"] and e["attempt_id"] == verify["attempt_id"] and
                    e["candidate"] == binding and e["acceptance_spec"] == verify["acceptance_spec"] and
                    e["criterion_id"] == cid and fixture["criterion_id"] == cid and fixture["subject"] == binding,
                    "evidence candidate/task/criterion binding mismatch")
            require(e["evaluation_outcome"] == fixture["outcome"] == c["outcome"] and
                    all(v == "PASSED" for v in e["trust_checks"].values()),
                    "evidence verdict or trust assessment mismatch")
            require(time_of(e["evaluated_at"]) <= time_of(verify["recorded_at"]) < time_of(e["expires_at"]) and
                    time_of(verify["recorded_at"]) < time_of(fixture["valid_until"]), "stale result evidence")
            require(e["evaluator_id"] == trust["authorized_result_evaluator_id"] != trust["producer_id"] and
                    e["source_ref"] == trust["authorized_evaluator_source"] and
                    e["validity_scope_ref"] == d["fixture_context"]["validity_scope_ref"],
                    "independent evaluator or evidence scope mismatch")
            if accept["acceptance_status"] == "COMMITTED":
                require(time_of(accept["recorded_at"]) < min(time_of(e["expires_at"]),
                        time_of(fixture["valid_until"])), "acceptance uses expired evidence")
    failed = [cid for cid, c in results.items() if c["outcome"] == "FAILED"]
    passed = sum(c["outcome"] == "PASSED" for c in results.values())
    require(passed == len(results) or bool(failed), "unsupported incomplete result in these fixtures")
    require(verify["verification_outcome"] == ("FAILED" if failed else "PASSED") and
            accept["verification_outcome"] == verify["verification_outcome"] and
            verify["acceptance_committed"] is False, "aggregate verification mismatch")
    return binding, failed, passed


def check_halt(d, verify, accept, final, link, trace):
    h = d["halt_event"]
    t = time_of(h["recorded_at"])
    require(h["task_id"] == final["task_id"] and h["attempt_id"] == final["attempt_id"] and
            h["task_state_at_trigger"] == "VERIFYING" and h["from_state"] == "ECO_REUSE" and
            h["to_state"] == "SLEEP_HALT" and h["reason_code"] == "HALT_REQUIRED" and
            "EMERGENCY_STOP_REQUESTED" in h["halt_causes"], "halt trigger binding mismatch")
    require(h["emergency_stop_requested"] is True and h["emergency_latch_before"] is False and
            h["emergency_latch_after"] is True and h["upward_and_recovery_timers_invalidated"] is True,
            "emergency latch or timers invalid")
    require(h["ordinary_permission_revoked"] is True and h["logical_cutoff_required"] is True and
            h["logical_cutoff_initiated"] is True and
            time_of(h["ordinary_permission_revoked_at"]) == time_of(h["logical_cutoff_initiated_at"]) == t and
            time_of(verify["recorded_at"]) < t < time_of(accept["recorded_at"]) <= time_of(final["recorded_at"]),
            "halt must precede rejection and reconciliation")
    require(h["checkpoint_status"] == "NOT_ATTEMPTED" and h["checkpoint_reason"] == "IMMEDIATE_CUTOFF_REQUIRED",
            "checkpoint obstructs immediate cutoff")
    require(final["halt_event_ref"] == h["event_id"] and final["controller_decision"] == "HALT" and
            final["guards"]["mandatory_halt"] == "REQUIRED" and h["reconciliation_ref"] ==
            final["allocation"]["reconciliation_ref"] and h["rejected_acceptance_record_ref"] ==
            accept["record_id"] and h["lifecycle_transition_ref"] == final["record_id"], "halt references mismatch")
    require(accept["boundary_checks"]["no_mandatory_halt"] == "FAILED" and
            accept["boundary_checks"]["ordinary_verification_permitted"] == "FAILED" and
            accept["acceptance_status"] == "REJECTED" and accept["allocation"] == verify["allocation"],
            "halt allowed acceptance or additional verification")
    require(h["ordinary_energy_after_halt_mj"] == 0 and
            all(r["limits"]["energy_consumed_mj"] == verify["limits"]["energy_consumed_mj"]
                for r in (accept, final, link)) and trace[-1]["operation"] == "RELEASE",
            "ordinary energy consumed after halt")
    timeline = d["halt_timeline"]
    events = ["RESULT_VERIFICATION_PASSED", "EMERGENCY_STOP_REQUESTED",
              "REVOKE_ORDINARY_PERMISSION_AND_LATCH_HALT", "INITIATE_LOGICAL_CUTOFF",
              "REJECT_ACCEPTANCE", "HOLD_AND_RELEASE_UNUSED_ALLOCATION", "REQUEST_WITHDRAWN_LATCH_REMAINS_ACTIVE"]
    require([x["event"] for x in timeline] == events and [x["sequence"] for x in timeline] == list(range(1, 8)),
            "halt timeline order mismatch")
    require(all(time_of(a["recorded_at"]) <= time_of(b["recorded_at"]) for a, b in zip(timeline, timeline[1:])),
            "halt timeline time reversal")
    require(timeline[0]["record_ref"] == verify["record_id"] and timeline[4]["record_ref"] == accept["record_id"] and
            timeline[5]["record_ref"] == final["record_id"] and
            all(timeline[i]["halt_event_ref"] == h["event_id"] for i in (1, 2, 3, 6)), "halt timeline reference mismatch")
    require(all(time_of(timeline[i]["recorded_at"]) == t for i in (1, 2, 3)),
            "halt boundary timeline mismatch")
    w = h["request_withdrawal"]
    require(time_of(w["recorded_at"]) >= t and w["emergency_stop_requested"] is False and
            w["emergency_latch"] is True and w["operating_mode"] == "SLEEP_HALT" and
            w["ordinary_execution_permitted"] is False and w["latch_reset_authorized"] is False and
            w["recovery_authorized"] is False and w["recovery_check_status"] == "NOT_STARTED",
            "latch withdrawn or recovery bypassed")


def validate_scenario(filename, d, schema_validators):
    require(filename in CASES, "unknown Phase 3 scenario")
    require(d["scenario_version"] == "0.1.0", "unsupported scenario version")
    records, by_id, groups = validate_record_entries(d, schema_validators)
    bind_common(d, records)
    task = d["task"]
    criteria = unique_by(task["acceptance_spec"]["mandatory_criteria"], "criterion_id")
    require(criteria, "no mandatory criteria")
    fixture_evidence = unique_by(d["fixture_evidence"], "ref")
    kinds = [r.get("record_type", "LIFECYCLE") for r in records]
    admitted = CASES[filename][1] is not None
    expected_kinds = ["ASSET_ELIGIBILITY", "PREFLIGHT", "PLAN_DECISION", "LIFECYCLE"]
    if admitted:
        expected_kinds += ["LIFECYCLE", "RESULT_VERIFICATION", "ACCEPTANCE", "LIFECYCLE", "RESULT_LINK"]
    require(kinds == expected_kinds, "missing, extra, or out-of-order record")
    elig, pre, plan, first_life = records[:4]
    asset = check_asset(d, elig, fixture_evidence, filename)
    require(set(pre["mandatory_criterion_ids"]) == set(criteria), "preflight criterion mismatch")
    require(not elig["admission_committed"] and not pre["admission_committed"] and
            plan["preflight_record_ref"] == pre["record_id"] and plan["execution_plan_ref"] == pre["plan_ref"] and
            plan["considered_asset_record_refs"] == [elig["record_id"]] and
            plan["lifecycle_transition_ref"] == first_life["record_id"], "admission reference mismatch")
    life = [r for r in records if "record_type" not in r]
    state = task["initial_state"]
    for r in life:
        require(r["task_state_before"] == state, "task lifecycle discontinuity")
        state = r["task_state_after"]
    final = life[-1]
    require(final["ordinary_execution_permitted_after"] is False and final["task_state_after"] in
            ("HOLD", "ABORTED", "COMPLETED"), "final disposition permits ordinary work")
    total, components = check_energy(d, records, by_id, plan, pre, admitted)
    ex = d["expected"]
    strategy = plan.get("strategy")
    outcome = "NOT_STARTED"
    acceptance_status = "NOT_COMMITTED"
    committed = 0
    failed, passed = [], 0
    if admitted:
        verifying, verify, accept, final, link = records[4:]
        require(len(groups) == 2 and any({r["record_id"] for r in g} == {plan["record_id"], first_life["record_id"]}
                for g in groups.values()) and any({r["record_id"] for r in g} == {accept["record_id"], final["record_id"]}
                for g in groups.values()), "admission or final atomic pair absent")
        require(plan["decision"] == first_life["controller_decision"] == "ADMIT" and
                plan["admission_committed"] is True and pre["preflight_status"] == "ELIGIBLE" and
                elig["eligibility_status"] == "ELIGIBLE" and plan["admission_commit_id"] ==
                first_life["admission_commit_id"] and first_life["preflight_record_ref"] == pre["record_id"],
                "invalid committed admission")
        require(plan["selected_sources"] == [{"asset": elig["asset"], "eligibility_record_ref": elig["record_id"]}],
                "selected RAS source differs from eligibility")
        require([r["task_state_after"] for r in life] == ["EXECUTING", "VERIFYING", CASES[filename][0]],
                "admitted lifecycle order invalid")
        aid = plan["allocation_grant"]["allocation_id"]
        require(all(r["allocation"]["allocation_id"] == aid for r in (first_life, verifying, verify, accept, final)) and
                link["allocation_id"] == aid and final["allocation"]["disposition"] == "RELEASED",
                "allocation lifecycle binding mismatch")
        require(all(r["execution_plan_ref"] == plan["execution_plan_ref"] for r in (first_life, verifying, final, link)),
                "execution plan reference mismatch")
        binding, failed, passed = check_result(d, verify, accept, fixture_evidence, asset, criteria)
        require(verifying["candidate"] == link["candidate"] == binding and
                strategy == verify["strategy"] == link["strategy"] and link["source_asset_refs"] == verify["source_asset_refs"],
                "candidate/strategy/asset result link mismatch")
        require(accept["verification_record_ref"] == link["verification_record_ref"] == verify["record_id"] and
                accept["lifecycle_transition_ref"] == link["lifecycle_transition_ref"] == final["record_id"] and
                link["admitted_plan_record_ref"] == plan["record_id"] and link["acceptance_record_ref"] == accept["record_id"] and
                accept["task_state_before"] == "VERIFYING" and accept["task_state_after"] == final["task_state_after"],
                "acceptance/result link reference mismatch")
        outcome, acceptance_status = verify["verification_outcome"], accept["acceptance_status"]
        require(link["verification_outcome"] == outcome, "result link verification mismatch")
        committed = int(acceptance_status == "COMMITTED")
        if committed:
            require(time_of(accept["recorded_at"]) < time_of(asset["valid_until"]) and
                    all(time_of(accept["recorded_at"]) < time_of(fixture_evidence[ref]["valid_until"])
                        for check in elig["checks"].values() for ref in check["evidence_refs"]),
                    "source evidence expired before acceptance")
            c = final["completion"]
            require(final["task_state_after"] == "COMPLETED" and outcome == "PASSED" and
                    c["candidate"] == binding and c["verification_record_ref"] == verify["record_id"] and
                    c["acceptance_record_ref"] == accept["record_id"] and c["acceptance_commit_id"] ==
                    accept["acceptance_commit_id"] == link["acceptance_commit_id"] and link["acceptance_status"] == "COMMITTED" and
                    accept["allocation"]["verification_remaining_required_mj"] == 0, "invalid completion commit")
        else:
            require(final["task_state_after"] != "COMPLETED" and "completion" not in final and
                    "acceptance_commit_id" not in accept and "acceptance_commit_id" not in link and
                    link["acceptance_status"] == "NOT_COMMITTED" and final["candidate"] == binding and
                    final["verification_record_ref"] == verify["record_id"], "rejected candidate granted completion")
        require(final["allocation"]["reconciliation_ref"] == d["fixture_context"]["reconciliation_ref"],
                "reconciliation reference mismatch")
        require(accept["allocation"]["verification_consumed_mj"] ==
                components["verification_mj"] + components["acceptance_checks_mj"], "verification cost mismatch")
        if filename == "verification-failed.json":
            require(failed == ["relevance"] and passed == 4 and final["limits"]["attempts_used"] ==
                    final["limits"]["max_attempts"] and final["guards"]["resumption_permitted"] == "FAILED" and
                    task["future_readmission_permitted"] is False, "verification failure or exhausted retry absent")
        if filename == "emergency-interruption.json":
            check_halt(d, verify, accept, final, link, d["energy_trace"])
        else:
            require("halt_event" not in d and final["guards"]["mandatory_halt"] == "NOT_REQUIRED",
                    "unexpected emergency halt")
    else:
        require(not groups and strategy is None and elig["eligibility_status"] == "REJECTED" and
                pre["preflight_status"] == "BLOCKED" and plan["admission_committed"] is False and
                plan["decision"] == final["controller_decision"] and "fixture_candidate" not in d and
                "allocation_grant" not in plan and "allocation" not in final, "blocked task gained admission")
        if filename == "ras-reuse-rejected.json":
            require(task["alternatives_permitted"] is False and task["future_readmission_permitted"] is False and
                    plan["guards"]["budget_feasible"] == "PASSED", "source rejection fixture policy mismatch")
        else:
            require(pre["planned_total_requirement_mj"] > pre["available_energy_mj"] and
                    pre["preflight_checks"]["verification_cost_included"] is True and
                    plan["guards"]["budget_feasible"] == "FAILED" and task["future_readmission_permitted"] is True and
                    d["proposed_plan_context"]["verification_omission_permitted"] is False and
                    d["proposed_plan_context"]["safety_reserve_use_permitted"] is False,
                    "budget shortfall or verification protection absent")
        require(final["guards"]["mandatory_halt"] == "NOT_REQUIRED", "task-only deferral became system halt")
    actual_tuple = (state, strategy, outcome, acceptance_status, final["operating_mode"])
    require(actual_tuple == CASES[filename], f"scenario outcome mismatch: {actual_tuple}")
    last = d["energy_trace"][-1]
    actual = {
        "final_task_state": state, "strategy": strategy, "verification_outcome": outcome,
        "acceptance_status": acceptance_status, "operating_mode": final["operating_mode"],
        "admission_commit_count": int(admitted), "allocation_grant_count": int(admitted),
        "acceptance_commit_count": committed, "candidate_created": admitted,
        "ordinary_execution_permitted": final["ordinary_execution_permitted_after"],
        "planned_requirement_mj": pre["planned_total_requirement_mj"],
        "mandatory_verification_mj": pre["planned_verification_mj"],
        "energy_consumed_mj": total["CONSUME"], "unused_allocation_released_mj": total["RELEASE"],
        "final_battery_energy_mj": last["battery_energy_mj"], "final_committed_energy_mj": last["committed_energy_mj"],
        "final_available_energy_mj": last["available_energy_mj"], "safety_reserve_mj": last["safety_reserve_mj"],
        "final_commitment_deficit_mj": last["commitment_deficit_mj"], "final_budget_snapshot_ref": last["snapshot_id"],
        "task_attempts_used": final["limits"]["attempts_used"], "asset_eligibility_status": elig["eligibility_status"],
        "source_lifecycle_status": asset["lifecycle_status"], "preflight_status": pre["preflight_status"],
        "controller_decision": plan["decision"], "system_halt_required": "halt_event" in d,
        "ordinary_energy_shortfall_mj": max(0, pre["planned_total_requirement_mj"] - pre["available_energy_mj"]),
        "automatic_retry_permitted": task.get("automatic_retry_permitted", False),
        "fresh_authorized_readmission_required": state == "HOLD",
        "failed_mandatory_criterion_ids": failed, "passed_mandatory_criterion_count": passed,
        "adaptation_consumed_mj": components["adaptation_mj"], "generation_consumed_mj": components["generation_mj"],
        "candidate_disclosed": False,  # scenario has no publication action; not runtime evidence
    }
    if admitted:
        actual["source_candidate_digest_equal"] = asset["content_digest"] == d["fixture_candidate"]["content_digest"]
    if "prior_source_verification" in asset:
        actual["source_verification_status"] = asset["prior_source_verification"]["current_status"]
        actual["asset_reuse_authorization_status"] = asset["reuse_authorization"]["current_status"]
    if "proposed_plan_context" in d:
        actual["proposed_strategy"] = d["proposed_plan_context"]["strategy"]
    if "halt_event" in d:
        h = d["halt_event"]
        actual.update(emergency_latch_active=h["emergency_latch_after"],
                      ordinary_energy_after_halt_mj=h["ordinary_energy_after_halt_mj"],
                      checkpoint_attempted=h["checkpoint_status"] != "NOT_ATTEMPTED",
                      recovery_authorized=h["request_withdrawal"]["recovery_authorized"])
    required_expectations = {"final_task_state", "strategy", "verification_outcome", "acceptance_status",
                             "acceptance_commit_count", "energy_consumed_mj", "unused_allocation_released_mj",
                             "final_battery_energy_mj", "final_committed_energy_mj", "final_available_energy_mj",
                             "safety_reserve_mj", "planned_requirement_mj", "ordinary_execution_permitted", "task_attempts_used"}
    require(required_expectations <= set(ex), "missing mandatory expected outcomes")
    for k, v in ex.items():
        require(k in actual and type(v) is type(actual[k]) and v == actual[k],
                f"expected {k} differs from computed value: {v!r} vs {actual.get(k)!r}")
    return len(records), by_id.keys(), d["scenario_id"], task["task_id"]


def run_negative_tests(fixtures, schema_validators):
    """Mutate copies only. A schema-valid semantic tamper must also be rejected."""
    cases = []
    def add(filename, name, edit):
        clone = deepcopy(fixtures[filename])
        edit(clone)
        cases.append((filename, name, clone))

    def record(d, kind):
        return next(e["record"] for e in d["records"] if e["record"].get("record_type") == kind)

    direct, adapted = "ras-direct-reuse.json", "ras-adapted-reuse.json"
    reject, hold = "ras-reuse-rejected.json", "insufficient-energy-hold.json"
    fail, emergency = "verification-failed.json", "emergency-interruption.json"
    add(direct, "duplicate record ID", lambda d: d["records"][1]["record"].update(record_id=d["records"][0]["record"]["record_id"]))
    add(direct, "wrong previous record", lambda d: record(d, "RESULT_VERIFICATION").update(previous_record_ref="wrong"))
    add(direct, "wrong eligibility reference", lambda d: record(d, "PLAN_DECISION")["selected_sources"][0].update(eligibility_record_ref="wrong"))
    add(direct, "wrong acceptance link", lambda d: record(d, "RESULT_LINK").update(acceptance_record_ref="wrong"))
    add(direct, "changed source bytes", lambda d: d["fixture_asset"].update(content="tampered"))
    add(adapted, "changed candidate bytes", lambda d: d["fixture_candidate"].update(content="tampered"))
    add(adapted, "reuse source trust as result acceptance", lambda d: d["adaptation"].update(source_verification_inherited_as_result_acceptance=True))
    add(direct, "unlisted schema path", lambda d: d["records"][0].update(schema="../outside.json"))
    add(direct, "grant exceeding plan", lambda d: record(d, "PLAN_DECISION")["allocation_grant"].update(unspent_allocation_mj=100000))
    add(direct, "release as recharge", lambda d: d["energy_trace"][-1].update(battery_energy_mj=960))
    add(direct, "reserve reduction", lambda d: d["energy_trace"][-1].update(safety_reserve_mj=100))
    add(direct, "counter reset", lambda d: record(d, "RESULT_LINK")["limits"].update(energy_consumed_mj=0))
    add(direct, "duplicate criterion", lambda d: record(d, "RESULT_VERIFICATION")["mandatory_results"].append(deepcopy(record(d, "RESULT_VERIFICATION")["mandatory_results"][0])))
    add(direct, "expired candidate evidence", lambda d: record(d, "RESULT_VERIFICATION")["mandatory_results"][0]["evidence"][0].update(expires_at="2026-12-21T00:00:00Z"))
    add(direct, "source evidence expires before acceptance", lambda d: d["fixture_evidence"][0].update(valid_until="2026-12-22T00:00:05Z"))
    add(direct, "producer as evaluator", lambda d: record(d, "RESULT_VERIFICATION")["mandatory_results"][0]["evidence"][0].update(evaluator_id=d["fixture_context"]["trust_policy"]["producer_id"]))
    add(reject, "false source eligibility", lambda d: record(d, "ASSET_ELIGIBILITY").update(eligibility_status="ELIGIBLE"))
    add(hold, "false preflight eligibility", lambda d: record(d, "PREFLIGHT").update(preflight_status="ELIGIBLE"))
    add(hold, "execution permitted in HOLD", lambda d: d["records"][-1]["record"].update(ordinary_execution_permitted_after=True))
    add(fail, "false verification pass", lambda d: record(d, "RESULT_VERIFICATION").update(verification_outcome="PASSED"))
    add(fail, "fake acceptance commit", lambda d: record(d, "ACCEPTANCE").update(acceptance_status="COMMITTED", task_state_after="COMPLETED", acceptance_commit_id="fake"))
    add(emergency, "halt permits acceptance", lambda d: record(d, "ACCEPTANCE").update(acceptance_status="COMMITTED", task_state_after="COMPLETED", acceptance_commit_id="fake"))
    add(emergency, "latch reset on withdrawal", lambda d: d["halt_event"]["request_withdrawal"].update(emergency_latch=False))
    add(emergency, "post-halt ordinary energy", lambda d: d["halt_event"].update(ordinary_energy_after_halt_mj=1))
    add(emergency, "checkpoint delays cutoff", lambda d: d["halt_event"].update(checkpoint_status="ATTEMPTED"))
    add(emergency, "wrong halt reference", lambda d: next(e["record"] for e in d["records"] if e["record"].get("task_state_after") == "HOLD" and "halt_event_ref" in e["record"]).update(halt_event_ref="wrong"))
    add(direct, "forged expected outcome", lambda d: d["expected"].update(final_task_state="HOLD"))
    count = 0
    for filename, label, data in cases:
        try:
            validate_scenario(filename, data, schema_validators)
        except ValidationFailure:
            print(f"[PASS] Reject mutation: {label}")
            count += 1
        else:
            raise ValidationFailure(f"mutation escaped validation: {label}")
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent,
                        help="repository root (default: script parent directory's parent)")
    args = parser.parse_args()
    try:
        root = args.root.resolve()
        schema_validators = validators(root)
        print(f"[PASS] {len(schema_validators)} Draft 2020-12 schemas")
        fixtures = {}
        global_ids, scenario_ids, tasks = set(), set(), set()
        count = 0
        for filename in CASES:
            data = load_json(root / "examples" / filename)
            fixtures[filename] = data
            n, ids, scenario_id, task = validate_scenario(filename, data, schema_validators)
            require(not global_ids.intersection(ids) and scenario_id not in scenario_ids and task not in tasks,
                    "record, scenario or task identity collision across fixtures")
            global_ids.update(ids)
            scenario_ids.add(scenario_id)
            tasks.add(task)
            count += n
            print(f"[PASS] {filename}: {n} records; outcome={data['expected']['final_task_state']}")
        mutations = run_negative_tests(fixtures, schema_validators)
        print(f"[PASS] Phase 3: {len(fixtures)} scenarios, {count} records, {mutations} rejected mutations")
        print("Scope: logical simulation fixtures only; not physical safety or live RAS certification.")
        return 0
    except (ValidationFailure, OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        print(f"[FAIL] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[FAIL] Unexpected {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
