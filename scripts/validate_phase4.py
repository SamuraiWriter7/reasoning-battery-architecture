#!/usr/bin/env python3
"""RBA v0.1.0 Phase 4: shared-ledger reference validation.

Run from the repository: python scripts/validate_phase4.py
This is a scoped accounting validator, not proof of full Phase 4 conformance.
--require-complete fails until every required integration case is implemented.
"""

import argparse
import copy
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path

try:
    from jsonschema import Draft202012Validator, FormatChecker, validators
except ImportError:
    print("[FAIL] jsonschema is required (pip install 'jsonschema>=4,<5')")
    sys.exit(1)

MAX_INT = 9007199254740991
SCHEMA_PATH = "schemas/energy-ledger-event.schema.json"
SHARED_PATH = "examples/shared-energy-budget.json"
INVALID_PATH = "examples/invalid-energy-ledger.json"
RECONCILIATION_PATH = "examples/energy-ledger-reconciliation.json"
REQUIRED = (
    "specs/energy-accounting.md", "specs/invariants.md",
    SCHEMA_PATH, SHARED_PATH, INVALID_PATH, RECONCILIATION_PATH,
)
ACTIVE_MODES = {"HIGH_POWER", "NORMAL", "ECO_REUSE"}
ALLOCATION_KEYS = (
    "task_id", "attempt_id", "allocation_id",
    "admission_commit_id", "execution_plan_ref",
)
# These identify the scenarios exercised by this validator, not merely IDs
# appearing in the fixture. P4-05 and P4-24 still need cross-state tests.
COVERED = {"P4-01", "P4-02", "P4-03", "P4-04", "P4-06", "P4-07", "P4-08", "P4-09"}
# P4-21 remains partial until verification/acceptance denial is exercised.
PARTIAL = {"P4-05", "P4-10", "P4-15", "P4-21", "P4-24"}
ALL_CASES = {f"P4-{n:02d}" for n in range(1, 26)}
NEGATIVE_CODES = {
    **{f"IL-{i:02d}": "SCHEMA_INVALID" for i in range(1, 7)},
    "IL-07": "ALLOCATION_OVERCONSUMPTION",
    "IL-08": "ALLOCATION_OVERRELEASE",
    "IL-09": "SNAPSHOT_MISMATCH",
    "IL-10": "SNAPSHOT_MISMATCH",
    "IL-11": "STALE_LEDGER_REVISION",
    "IL-12": "BROKEN_CAUSAL_PREDECESSOR",
    "IL-13": None,
    "IL-14": "CONFLICTING_EVENT_ID",
    "IL-15": "STALE_SAFETY_EPOCH",
    "IL-16": "INSUFFICIENT_AVAILABLE_ENERGY",
    "IL-17": "PROTECTED_RESERVE_BREACH",
    "IL-18": "SAFETY_RESERVE_EXCEEDED",
}


class ValidationFailure(Exception):
    """Unexpected validation outcome or invalid fixture."""


class Denied(Exception):
    """A proposed operation was rejected by an independently evaluated guard."""

    def __init__(self, code, detail, guards=()):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.guards = tuple(guards) or (code,)


def require(test, message):
    if not test:
        raise ValidationFailure(message)


def guard(test, code, detail):
    if not test:
        raise Denied(code, detail)


def equal(actual, expected, label):
    # Canonical JSON comparison distinguishes true from 1 and 1.0 from 1.
    require(canonical(actual) == canonical(expected), f"{label}: expected {expected!r}, got {actual!r}")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def integer(value, label, minimum=0):
    require(type(value) is int and minimum <= value <= MAX_INT, f"{label}: invalid integer")
    return value


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def reject_constant(value):
    raise ValidationFailure(f"non-finite JSON constant: {value}")


def finite_float(value):
    result = float(value)
    require(math.isfinite(result), f"non-finite numeric value: {value}")
    return result


def read_json(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream, object_pairs_hook=unique_object,
                         parse_constant=reject_constant, parse_float=finite_float)


# JSON Schema's default integer semantics also accept 1.0. RBA's simulation
# profile deliberately requires the actual JSON integer representation.
StrictValidator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda checker, value: type(value) is int
    ),
)
FORMATS = FormatChecker()


@FORMATS.checks("date-time", raises=(ValueError, TypeError))
def check_datetime(value):
    if not isinstance(value, str):
        return True
    pattern = r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?([Zz]|[+-][0-9]{2}:[0-9]{2})"
    if not re.fullmatch(pattern, value):
        return False
    normalized = value.upper().replace("Z", "+00:00")
    return datetime.fromisoformat(normalized).tzinfo is not None


def schema_error(validator, value):
    errors = sorted(validator.iter_errors(value), key=lambda e: (list(map(str, e.absolute_path)), e.message))
    if errors:
        error = errors[0]
        return f"{'/'.join(map(str, error.absolute_path)) or '$'}: {error.message}"
    return None


def derive(snapshot):
    b = integer(snapshot["battery_energy_mj"], "battery")
    r = integer(snapshot["safety_reserve_mj"], "reserve")
    seen = set()
    task_attempts = set()
    committed = 0
    for a in snapshot["allocations"]:
        aid = a["allocation_id"]
        require(aid not in seen, f"duplicate allocation ID: {aid}")
        seen.add(aid)
        pair = (a["task_id"], a["attempt_id"])
        require(pair not in task_attempts, f"duplicate allocation for task attempt: {pair}")
        task_attempts.add(pair)
        g = integer(a["granted_mj"], "granted", 1)
        c = integer(a["consumed_mj"], "consumed")
        rel = integer(a["released_mj"], "released")
        left = integer(a["unspent_mj"], "unspent")
        require(g - c - rel == left, f"allocation counter mismatch: {aid}")
        require(a["status"] in {"ACTIVE", "CLOSED"}, f"invalid allocation status: {aid}")
        require(a["status"] != "CLOSED" or left == 0, f"closed allocation has balance: {aid}")
        committed += left
    integer(committed, "committed sum")
    budget = max(0, b - r)
    snapshot.update(budget_mj=budget, committed_mj=committed,
                    available_mj=max(0, budget-committed),
                    deficit_mj=max(0, committed-budget))
    return snapshot


class Ledger:
    def __init__(self, fixture, event_validator, snapshot_validator):
        self.ev = event_validator
        self.sv = snapshot_validator
        self.snapshot_id = fixture["initial_snapshot_id"]
        self.s = copy.deepcopy(fixture["initial_snapshot"])
        require(not schema_error(self.sv, self.s), "initial snapshot schema invalid")
        equal(derive(copy.deepcopy(self.s)), self.s, "initial snapshot derived balances")
        require(self.s["revision"] == 0 and not self.s["allocations"],
                "shared fixture must start at revision zero without allocations")
        self.ctrl = copy.deepcopy(fixture["controller_inputs"])
        require(self.ctrl["operating_mode"] in ACTIVE_MODES, "invalid initial active mode")
        equal(self.ctrl["safety_epoch"], self.s["safety_epoch"], "initial safety epoch")
        for k in ("emergency_latched", "safety_telemetry_valid", "power_safe", "thermal_safe"):
            require(type(self.ctrl[k]) is bool, f"invalid safety input: {k}")
        self.tasks = {}
        for t in self.ctrl["task_inputs"]:
            tid = t["task_id"]
            require(tid not in self.tasks, f"duplicate task {tid}")
            require(t["initial_state"] == "PENDING", "new task must be PENDING")
            require(type(t["authorization_valid"]) is bool, "invalid authorization input")
            for k in ("max_energy_mj", "max_attempts", "max_elapsed_ms"):
                integer(t[k], k, 1)
            require(t["initial_energy_consumed_mj"] == 0 and t["initial_attempts_used"] == 0,
                    "new fixture task has nonzero counters")
            plans = {}
            for p in t["plans"]:
                pid = p["execution_plan_ref"]
                require(pid not in plans, f"duplicate plan {pid}")
                total = integer(p["total_energy_mj"], "plan total", 1)
                reasoning = integer(p["reasoning_energy_mj"], "reasoning cost")
                verification = integer(p["mandatory_verification_energy_mj"], "verification cost", 1)
                require(reasoning + verification == total <= t["max_energy_mj"], "invalid plan cost")
                require(p["compatible_modes"] and set(p["compatible_modes"]) <= ACTIVE_MODES,
                        "invalid compatible modes")
                plans[pid] = p
            self.tasks[tid] = dict(input=t, plans=plans, state="PENDING",
                                   used=0, attempts=0, elapsed=0, permission=False,
                                   revalidation_required=False, revalidation_ref=None)
        self.history = {}
        self.dispatches = set()
        self.commits = 0
        self.safety_consumed_mj = 0
        self.charged_mj = 0
        self.uncertain_observation_ref = None
        self.safety_operations = set()
        self.evidence_ids = set()
        self.last_reconciliation_ref = None

    def fingerprint(self):
        return canonical(dict(snapshot=self.s, tasks=self.tasks, history=self.history,
                              controller=self.ctrl, dispatches=sorted(self.dispatches), commits=self.commits,
                              safety_consumed_mj=self.safety_consumed_mj, charged_mj=self.charged_mj,
                              uncertain_observation_ref=self.uncertain_observation_ref,
                              safety_operations=sorted(self.safety_operations),
                              evidence_ids=sorted(self.evidence_ids),
                              last_reconciliation_ref=self.last_reconciliation_ref))

    def task_map(self, name):
        return {tid: t[name] for tid,t in self.tasks.items()}

    def check_controller(self, expected):
        values = {
            "task_states": self.task_map("state"),
            "ordinary_permission": self.task_map("permission"),
            "task_cumulative_consumption_mj": self.task_map("used"),
            "system_halt_required": self.halt_required(),
            "revalidation_required": any(t["revalidation_required"] for t in self.tasks.values()),
        }
        for key, value in expected.items():
            require(key in values, f"unknown controller assertion {key}")
            equal(values[key], value, key)

    def halt_required(self):
        return (self.ctrl["emergency_latched"] or
                not all(self.ctrl[k] for k in ("safety_telemetry_valid", "power_safe", "thermal_safe")) or
                self.s["battery_energy_mj"] <= self.s["safety_reserve_mj"])

    def block_if_needed(self):
        if self.halt_required() or self.s["deficit_mj"] or self.s["accounting_status"] != "RECONCILED":
            for t in self.tasks.values():
                if t["state"] == "EXECUTING":
                    t["permission"] = False
                    t["revalidation_required"] = True
                    t["revalidation_ref"] = None

    def task_plan(self, q):
        tid = q.get("task_id")
        guard(tid in self.tasks, "INVALID_TASK_AUTHORIZATION", "unknown task")
        t = self.tasks[tid]
        i = t["input"]
        guard(q.get("attempt_id") == i["attempt_id"], "INVALID_TASK_BINDING", "wrong attempt")
        pid = q.get("execution_plan_ref")
        guard(pid in t["plans"], "INVALID_TASK_BINDING", "unknown execution plan")
        guard(i["authorization_valid"] is True and q.get("authorization_ref") == i["authorization_ref"],
              "INVALID_TASK_AUTHORIZATION", "invalid authorization")
        return t, t["plans"][pid]

    def bound_allocation(self, q):
        a = next((a for a in self.s["allocations"] if a["allocation_id"] == q.get("allocation_id")), None)
        guard(a is not None and a["status"] == "ACTIVE", "INVALID_ALLOCATION", "missing or closed allocation")
        guard(all(a[k] == q.get(k) for k in ALLOCATION_KEYS), "INVALID_TASK_BINDING", "allocation identity mismatch")
        return a

    def current_guards(self, t, plan):
        guard(not self.halt_required() and self.ctrl["operating_mode"] in ACTIVE_MODES,
              "MANDATORY_HALT", "safety or active-mode guard failed")
        guard(self.s["accounting_status"] == "RECONCILED", "UNCERTAIN_ACCOUNTING", "accounting unresolved")
        guard(self.s["deficit_mj"] == 0, "COMMITMENT_DEFICIT", "positive commitment deficit")
        guard(self.ctrl["operating_mode"] in plan["compatible_modes"], "MODE_INCOMPATIBLE", "plan mode mismatch")
        guard(t["elapsed"] < t["input"]["max_elapsed_ms"], "TASK_LIMIT_EXCEEDED", "elapsed limit")

    def reservation_guard(self, q, amount):
        t, plan = self.task_plan(q)
        self.current_guards(t, plan)
        guard(t["state"] == "PENDING", "INVALID_LIFECYCLE", "initial grant requires PENDING")
        guard(t["attempts"] < t["input"]["max_attempts"], "TASK_LIMIT_EXCEEDED", "attempt limit")
        guard(amount == plan["total_energy_mj"] and t["used"] + amount <= t["input"]["max_energy_mj"],
              "INVALID_PLAN_BUDGET", "grant does not match plan or cumulative cap")
        guard(amount <= self.s["available_mj"], "INSUFFICIENT_AVAILABLE_ENERGY", "shared available energy exceeded")
        return t

    def dispatch_guard(self, q, amount, bound=None):
        a = self.bound_allocation(q)
        t, plan = self.task_plan(q)
        failures = []
        if self.s["battery_energy_mj"] - amount < self.s["safety_reserve_mj"]:
            failures.append("PROTECTED_RESERVE_BREACH")
        if amount > a["unspent_mj"]:
            failures.append("ALLOCATION_OVERCONSUMPTION")
        if self.s["deficit_mj"]:
            failures.append("COMMITMENT_DEFICIT")
        if self.s["accounting_status"] != "RECONCILED":
            failures.append("UNCERTAIN_ACCOUNTING")
        if not t["permission"]:
            failures.append("ORDINARY_PERMISSION_REVOKED")
        if failures:
            raise Denied(failures[0], "ordinary dispatch guard failed", failures)
        self.current_guards(t, plan)
        guard(t["state"] == "EXECUTING", "INVALID_LIFECYCLE", "task is not executing")
        bound = amount if bound is None else bound
        guard(type(bound) is int and amount <= bound <= a["unspent_mj"], "INVALID_STEP_BOUND", "step bound invalid")
        guard(t["used"] + bound <= t["input"]["max_energy_mj"], "TASK_LIMIT_EXCEEDED", "cumulative energy cap")
        guard(bound + plan["mandatory_verification_energy_mj"] <= a["unspent_mj"],
              "VERIFICATION_BUDGET_MISSING", "mandatory verification reserve not preserved")
        return t,a

    def check_common_proposal(self, q):
        guard(q.get("ledger_id") == self.s["ledger_id"], "LEDGER_ID_MISMATCH", "ledger ID")
        guard(q.get("previous_revision") == self.s["revision"], "STALE_LEDGER_REVISION", "stale revision")
        guard(q.get("safety_epoch") == self.s["safety_epoch"], "STALE_SAFETY_EPOCH", "stale safety epoch")

    def propose_uncommitted(self, q, evidence=None):
        self.check_common_proposal(q)
        if q["operation"] == "RESERVE":
            amount = integer(q["requested_energy_mj"], "requested_energy_mj", 1)
            guard(q.get("preflight_valid") is True, "PREFLIGHT_INVALID", "preflight missing")
            self.reservation_guard(q, amount)
        elif q["operation"] == "DISPATCH":
            amount = integer(q["authorized_step_bound_mj"], "authorized step", 1)
            self.dispatch_guard(q, amount)
        elif q["operation"] == "ESCALATE_MODE":
            guard(not self.halt_required(), "MANDATORY_HALT", "safety guard failed")
            guard(self.s["accounting_status"] == "RECONCILED", "UNCERTAIN_ACCOUNTING", "escalation requires trusted accounting")
            guard(self.s["deficit_mj"] == 0, "COMMITMENT_DEFICIT", "escalation requires no deficit")
            raise ValidationFailure("positive mode transitions require a dedicated mode validator")
        elif q["operation"] == "RECONCILIATION_CONFIRMED":
            guard(type(q.get("amount_mj")) is int and q["amount_mj"] == 0,
                  "INVALID_RECONCILIATION_AMOUNT", "reconciliation must not manufacture energy")
            self.reconciliation_guard(q, evidence)
        else:
            raise ValidationFailure("unsupported uncommitted proposal type")
        return "PERMIT"

    def require_evidence(self, e, evidence, kind):
        guard(isinstance(evidence, dict) and evidence.get("evidence_type") == kind,
              "EVIDENCE_INVALID", "missing/wrong simulated evidence")
        guard(e["evidence_refs"] == [evidence.get("evidence_id")],
              "EVIDENCE_INVALID", "event evidence reference mismatch")
        return evidence

    def match_evidence(self, e, evidence, keys):
        guard(all(e.get(k) == evidence.get(k) for k in keys),
              "EVIDENCE_INVALID", "evidence identity mismatch")

    def apply(self, e, evidence):
        error = schema_error(self.ev, e)
        guard(error is None, "SCHEMA_INVALID", error or "")
        eid = e["event_id"]
        if eid in self.history:
            guard(canonical(e) == canonical(self.history[eid]), "CONFLICTING_EVENT_ID", "duplicate event has different content")
            return "RETURN_ORIGINAL_DECISION"
        self.check_common_proposal(e)
        for k in ("accounting_boundary_id", "accounting_mode"):
            guard(e[k] == self.s[k], "ACCOUNTING_BOUNDARY_MISMATCH", k)
        guard(e["controller_id"] == self.ctrl["controller_id"], "INVALID_CONTROLLER", "wrong controller")
        guard(e["previous_event_ref"] == next(reversed(self.history), None),
              "BROKEN_CAUSAL_PREDECESSOR", "previous event mismatch")
        guard(e["sequence"] == self.commits+1 and e["resulting_revision"] == self.s["revision"]+1,
              "NONCONTIGUOUS_LEDGER_ORDER", "sequence or revision not contiguous")
        if not self.history:
            guard(e["initial_snapshot_ref"] == self.snapshot_id, "INITIAL_SNAPSHOT_MISMATCH", "initial reference")
        guard("resulting_snapshot" in e, "UNSUPPORTED_SNAPSHOT_REFERENCE", "inline snapshot required by current validator")
        guard(not any(ref in self.evidence_ids for ref in e["evidence_refs"]),
              "DUPLICATE_EVIDENCE", "evidence already applied to a different event")
        # Run the proposal on an isolated copy. No partial changes on denial.
        trial = copy.deepcopy(self)
        trial.apply_delta(e, evidence)
        trial.s["revision"] += 1
        derive(trial.s)
        require(not schema_error(trial.sv, trial.s), "derived snapshot outside schema range")
        guard(canonical(trial.s) == canonical(e["resulting_snapshot"]),
              "SNAPSHOT_MISMATCH", "claimed snapshot differs from independent replay")
        trial.block_if_needed()
        trial.history[eid] = copy.deepcopy(e)
        trial.evidence_ids.update(e["evidence_refs"])
        trial.commits += 1
        self.__dict__.update(trial.__dict__)
        return "COMMIT"

    def apply_delta(self, e, evidence):
        op, q = e["operation"], e["amount_mj"]
        if op == "RESERVE":
            t = self.reservation_guard(e, q)
            proof = self.require_evidence(e, evidence, "ADMISSION_INPUT")
            self.match_evidence(e, proof, ("task_id", "attempt_id", "execution_plan_ref",
                                           "authorization_ref", "admission_commit_id"))
            guard(proof.get("preflight_valid") is True and proof.get("expected_revision") == self.s["revision"]
                  and proof.get("requested_energy_mj") == q and proof.get("preflight_record_ref") == proof["evidence_id"],
                  "PREFLIGHT_INVALID", "preflight does not cover current grant")
            guard(not any(a["allocation_id"] == e["allocation_id"] or
                          (a["task_id"],a["attempt_id"]) == (e["task_id"],e["attempt_id"])
                          or a["admission_commit_id"] == e["admission_commit_id"]
                          for a in self.s["allocations"]), "DUPLICATE_ALLOCATION", "allocation/attempt already used")
            self.s["allocations"].append(dict(
                **{k:e[k] for k in ALLOCATION_KEYS}, status="ACTIVE", granted_mj=q,
                consumed_mj=0, released_mj=0, unspent_mj=q))
            t.update(state="EXECUTING", permission=True, attempts=t["attempts"]+1)
        elif op == "CONSUME":
            t,a = self.dispatch_guard(e, q)
            guard(e["dispatch_safety_epoch"] == self.s["safety_epoch"],
                  "STALE_SAFETY_EPOCH", "dispatch epoch mismatch")
            guard(e["consumption_context"] == "CURRENT_DISPATCH",
                  "UNSUPPORTED_DELAYED_ACCOUNTING", "pre-cutoff reconciliations need separate fixtures")
            proof = self.require_evidence(e, evidence, "DISPATCH_AND_CONSUMPTION_INPUT")
            self.match_evidence(e, proof, ALLOCATION_KEYS + ("authorization_ref","dispatch_safety_epoch"))
            guard(e["dispatch_ref"] == proof["evidence_id"] and e["dispatch_ref"] not in self.dispatches
                  and proof.get("dispatch_revision") == self.s["revision"] and proof.get("actual_consumption_mj") == q,
                  "EVIDENCE_INVALID", "dispatch does not cover this consumption")
            guard(type(proof.get("authorized_step_bound_mj")) is int, "INVALID_STEP_BOUND", "missing integer step bound")
            self.dispatch_guard(e, q, proof["authorized_step_bound_mj"])
            guard(t["revalidation_ref"] is None or proof.get("revalidation_ref") == t["revalidation_ref"],
                  "EVIDENCE_INVALID", "missing current revalidation link")
            elapsed = integer(proof["elapsed_ms"], "dispatch elapsed")
            guard(t["elapsed"] <= elapsed <= t["input"]["max_elapsed_ms"],
                  "TASK_LIMIT_EXCEEDED", "elapsed bound exceeded or reset")
            self.s["battery_energy_mj"] -= q
            a["consumed_mj"] += q
            a["unspent_mj"] -= q
            t["used"] += q
            t["elapsed"] = elapsed
            self.dispatches.add(e["dispatch_ref"])
        elif op == "RELEASE":
            a = self.bound_allocation(e)
            guard(q <= a["unspent_mj"], "ALLOCATION_OVERRELEASE", "release exceeds allocation")
            guard(self.s["accounting_status"] == "RECONCILED", "RECONCILIATION_REQUIRED", "unresolved accounting")
            proof = self.require_evidence(e, evidence, "LIFECYCLE_DISPOSITION_INPUT")
            t = self.tasks[e["task_id"]]
            guard(proof.get("task_id") == e["task_id"] and proof.get("attempt_id") == e["attempt_id"]
                  and proof.get("authorization_ref") == t["input"]["authorization_ref"]
                  and t["input"]["authorization_valid"] is True
                  and e.get("lifecycle_transition_ref") == proof["evidence_id"],
                  "EVIDENCE_INVALID", "disposition identity or authorization mismatch")
            guard(proof.get("task_state_before") == t["state"] == "EXECUTING"
                  and proof.get("task_state_after") == "HOLD",
                  "INVALID_LIFECYCLE", "current fixture supports EXECUTING to HOLD release")
            guard(proof.get("unresolved_consumption") is False
                  and proof.get("known_consumption_mj") == t["used"] == a["consumed_mj"]
                  and proof.get("requested_release_mj") == q == a["unspent_mj"],
                  "RECONCILIATION_REQUIRED", "full unused allocation must be reconciled")
            t.update(state="HOLD", permission=False, revalidation_required=False, revalidation_ref=None)
            a["released_mj"] += q
            a["unspent_mj"] -= q
            a["status"] = "CLOSED"
        elif op == "EXTERNAL_LOSS":
            proof = self.require_evidence(e, evidence, "EXTERNAL_LOSS_OBSERVATION")
            guard(proof.get("observed_loss_mj") == q and proof.get("accounting_revision") == self.s["revision"],
                  "EVIDENCE_INVALID", "loss observation mismatch")
            guard(q <= self.s["battery_energy_mj"], "RECONCILIATION_REQUIRED", "loss outside simulated battery")
            self.s["battery_energy_mj"] -= q
        elif op == "SAFETY_CONSUME":
            guard(q <= self.s["safety_reserve_mj"] and q <= self.s["battery_energy_mj"],
                  "SAFETY_RESERVE_EXCEEDED", "safety debit exceeds protected reserve or battery")
            proof = self.require_evidence(e, evidence, "SAFETY_OPERATION_INPUT")
            policy = self.ctrl.get("safety_operation", {})
            guard(policy.get("authorization_valid") is True
                  and policy.get("mandatory") is True
                  and e["authorization_ref"] == policy.get("authorization_ref")
                  and e["safety_operation_ref"] == policy.get("safety_operation_ref"),
                  "INVALID_SAFETY_AUTHORIZATION", "mandatory safety authority missing")
            self.match_evidence(e, proof, ("authorization_ref", "safety_operation_ref"))
            cap = integer(policy["max_consumption_mj"], "safety operation cap", 1)
            guard(e["safety_operation_ref"] not in self.safety_operations and q <= cap,
                  "SAFETY_OPERATION_LIMIT", "safety operation already applied or exceeds authorization")
            guard(proof.get("mandatory") is True
                  and proof.get("accounting_revision") == self.s["revision"]
                  and type(proof.get("reported_consumption_mj")) is int
                  and proof["reported_consumption_mj"] == q,
                  "EVIDENCE_INVALID", "safety consumption observation mismatch")
            self.s["battery_energy_mj"] -= q
            self.s["safety_reserve_mj"] -= q
            self.safety_consumed_mj += q
            integer(self.safety_consumed_mj, "total safety consumption")
            self.safety_operations.add(e["safety_operation_ref"])
        elif op == "CHARGE":
            proof = self.require_evidence(e, evidence, "CHARGE_OBSERVATION")
            guard(type(proof.get("observed_charge_mj")) is int
                  and proof["observed_charge_mj"] == q
                  and proof.get("accounting_revision") == self.s["revision"],
                  "EVIDENCE_INVALID", "charge observation mismatch")
            guard(self.s["battery_energy_mj"] + q <= MAX_INT,
                  "ENERGY_OVERFLOW", "charging exceeds configured finite range")
            self.s["battery_energy_mj"] += q
            self.charged_mj += q
            integer(self.charged_mj, "total charged")
        elif op in {"RESERVE_INCREASE", "RESERVE_DECREASE"}:
            proof = self.require_evidence(e, evidence, "SAFETY_RESERVE_POLICY_INPUT")
            policy = self.ctrl.get("safety_policy", {})
            guard(policy.get("authorization_valid") is True
                  and e["authorization_ref"] == policy.get("authorization_ref")
                  and e["safety_policy_ref"] == policy.get("safety_policy_ref")
                  and op in policy.get("authorized_adjustments", []),
                  "INVALID_SAFETY_POLICY", "reserve adjustment lacks current safety policy")
            self.match_evidence(e, proof, ("authorization_ref", "safety_policy_ref", "operation", "amount_mj"))
            guard(proof.get("accounting_revision") == self.s["revision"]
                  and proof.get("independent_of_ordinary_budget") is True,
                  "INVALID_SAFETY_POLICY", "reserve adjustment must be independent of ordinary affordability")
            required = integer(proof["min_required_after_mj"], "required safety reserve")
            floor = integer(policy["minimum_remaining_reserve_mj"], "policy reserve floor")
            after = self.s["safety_reserve_mj"] + (q if op == "RESERVE_INCREASE" else -q)
            guard(floor <= required <= after <= MAX_INT,
                  "RESERVE_POLICY_VIOLATION", "reserve adjustment violates safety minimum or finite range")
            self.s["safety_reserve_mj"] = after
        elif op == "MARK_UNCERTAIN":
            proof = self.require_evidence(e, evidence, "ACCOUNTING_UNCERTAINTY_INPUT")
            observation = proof.get("unresolved_observation_ref")
            guard(self.s["accounting_status"] == "RECONCILED"
                  and self.uncertain_observation_ref is None
                  and isinstance(observation, str) and bool(observation.strip())
                  and proof.get("accounting_revision") == self.s["revision"],
                  "EVIDENCE_INVALID", "uncertainty observation missing, stale or already unresolved")
            self.uncertain_observation_ref = observation
            self.s["accounting_status"] = "UNCERTAIN"
        elif op == "RECONCILIATION_CONFIRMED":
            proof = self.require_evidence(e, evidence, "RECONCILIATION_INPUT")
            self.reconciliation_guard(e, proof)
            self.s["accounting_status"] = "RECONCILED"
            self.last_reconciliation_ref = e["reconciliation_ref"]
            self.uncertain_observation_ref = None
            # Intentionally do not grant permission or clear a safety latch.
        else:
            raise ValidationFailure(f"operation {op} not implemented in this scoped validator")

    def reconciliation_guard(self, q, proof):
        auth = self.ctrl.get("reconciliation_authority", {})
        guard(auth.get("authorization_valid") is True
              and q.get("authorization_ref") == auth.get("authorization_ref")
              and auth.get("accounting_boundary_id") == self.s["accounting_boundary_id"],
              "INVALID_RECONCILIATION_AUTHORIZATION", "current reconciliation authority missing")
        guard(self.s["accounting_status"] == "UNCERTAIN" and bool(self.uncertain_observation_ref),
              "RECONCILIATION_STATE_INVALID", "no recorded unresolved observation")
        guard(isinstance(proof, dict) and proof.get("evidence_type") == "RECONCILIATION_INPUT"
              and proof.get("authorization_ref") == q.get("authorization_ref")
              and proof.get("reconciliation_ref") == q.get("reconciliation_ref")
              and proof.get("accounting_revision") == self.s["revision"]
              and proof.get("accounting_boundary_id") == self.s["accounting_boundary_id"]
              and proof.get("unresolved_observation_ref") == self.uncertain_observation_ref,
              "EVIDENCE_INVALID", "reconciliation evidence does not bind current uncertainty")
        guard(proof.get("complete_known_consumption") is True
              and proof.get("unresolved_discrepancy") is False
              and self.s["deficit_mj"] == 0,
              "RECONCILIATION_INCOMPLETE", "known consumption incomplete, discrepancy or deficit remains")
        guard(canonical(proof.get("source_event_refs")) == canonical(list(self.history))
              and canonical(proof.get("observed_battery_mj")) == canonical(self.s["battery_energy_mj"])
              and canonical(proof.get("observed_safety_reserve_mj")) == canonical(self.s["safety_reserve_mj"])
              and canonical(proof.get("known_task_consumption_mj")) == canonical(self.task_map("used"))
              and canonical(proof.get("known_safety_consumption_mj")) == canonical(self.safety_consumed_mj),
              "RECONCILIATION_MISMATCH", "evidence disagrees with independently replayed current ledger")


    def revalidate(self, q):
        guard(q["ledger_revision"] == self.s["revision"], "STALE_LEDGER_REVISION", "revalidation revision")
        guard(q["safety_epoch"] == self.s["safety_epoch"], "STALE_SAFETY_EPOCH", "revalidation epoch")
        t,plan = self.task_plan(q)
        a = self.bound_allocation(q)
        self.current_guards(t, plan)
        guard(t["state"] == "EXECUTING" and t["revalidation_required"] and not t["permission"],
              "INVALID_LIFECYCLE", "existing suspended execution required")
        for k in ("operating_mode","safety_telemetry_valid","emergency_latched","power_safe","thermal_safe"):
            guard(q[k] == self.ctrl[k], "EVIDENCE_INVALID", f"revalidation {k}")
        guard(q.get("preflight_context_current") is True, "PREFLIGHT_INVALID", "preflight context not current")
        bound = integer(q["authorized_step_bound_mj"], "step bound", 1)
        verification = plan["mandatory_verification_energy_mj"]
        guard(q["remaining_verification_cost_mj"] == verification and bound+verification <= a["unspent_mj"],
              "VERIFICATION_BUDGET_MISSING", "revalidation spending would omit mandatory verification")
        elapsed = integer(q["elapsed_ms"], "revalidation elapsed")
        guard(t["elapsed"] <= elapsed <= t["input"]["max_elapsed_ms"]
              and t["used"]+bound <= t["input"]["max_energy_mj"],
              "TASK_LIMIT_EXCEEDED", "revalidation cumulative limit")
        t.update(permission=True, revalidation_required=False,
                 revalidation_ref=q["evidence_id"], elapsed=elapsed)
        return "PERMIT_EXISTING_ALLOCATION"


def expected_denial(action):
    try:
        decision = action()
        return decision, None, ()
    except Denied as error:
        return "DENY", error.code, error.guards


def validate_shared(fixture, ev, sv):
    equal(fixture["schema_version"], "0.1.0", "shared version")
    equal(fixture["event_schema"], SCHEMA_PATH, "shared event schema")
    equal(fixture["profile"], "PHASE4_SIMULATED_RELEASE_ON_HOLD", "shared profile")
    ledger = Ledger(fixture, ev, sv)
    by_revision = {0: copy.deepcopy(ledger)}
    evidence_by_id = {}
    counts = {"committed_events":0,"rejected_proposals":0,"controller_revalidations":0}
    steps = fixture["steps"]
    equal([s["step_id"] for s in steps], [f"step-{i:02d}" for i in range(1,11)], "required shared steps")
    expected_operations = ["RESERVE","RESERVE","CONSUME","EXTERNAL_LOSS","RELEASE","CONSUME","RELEASE"]
    operations = []
    observed_balances = []
    expected_balances = [
        (1000, 200, 500, 300, 0),
        (1000, 200, 800, 0, 0),
        (900, 200, 700, 0, 0),
        (650, 200, 700, 0, 250),
        (650, 200, 400, 50, 0),
        (500, 200, 250, 50, 0),
        (500, 200, 0, 300, 0),
    ]
    expected_rejections = ["INSUFFICIENT_AVAILABLE_ENERGY","COMMITMENT_DEFICIT"]
    rejected = []
    for step in steps:
        sid, kind = step["step_id"], step["kind"]
        if kind == "COMMITTED_EVENT":
            e,proof = step["event"],step["evidence"]
            decision, code, _ = expected_denial(lambda: ledger.apply(e,proof))
            equal((decision,code), ("COMMIT",None), sid)
            equal(step["expected_decision"], "COMMIT", sid+" expected")
            ledger.check_controller(step["expected_controller"])
            operations.append(e["operation"])
            observed_balances.append(tuple(ledger.s[k] for k in (
                "battery_energy_mj", "safety_reserve_mj", "committed_mj",
                "available_mj", "deficit_mj")))
            evidence_by_id[e["event_id"]] = copy.deepcopy(proof)
            by_revision[ledger.s["revision"]] = copy.deepcopy(ledger)
            counts["committed_events"] += 1
        elif kind == "REJECTED_PROPOSAL":
            before = ledger.fingerprint()
            decision,code,_ = expected_denial(lambda: ledger.propose_uncommitted(step["proposal"]))
            equal(decision,"DENY",sid)
            equal(step["expected_decision"],decision,sid+" expected")
            equal(code,step["expected_violation_code"],sid+" reason")
            equal(ledger.fingerprint(),before,sid+" no mutation")
            equal(ledger.s,step["expected_snapshot"],sid+" snapshot")
            equal(step["expected_permission_change"],False,sid+" expected permission")
            rejected.append(code)
            counts["rejected_proposals"] += 1
        elif kind == "CONTROL_REVALIDATION":
            before = copy.deepcopy(ledger.s)
            decision,code,_ = expected_denial(lambda: ledger.revalidate(step["inputs"]))
            equal((decision,code),("PERMIT_EXISTING_ALLOCATION",None),sid)
            equal(step["expected_decision"],decision,sid+" expected")
            equal(ledger.s,before,sid+" ledger unchanged")
            equal(ledger.s,step["expected_snapshot"],sid+" snapshot")
            ledger.check_controller(step["expected_controller"])
            counts["controller_revalidations"] += 1
        else:
            raise ValidationFailure(f"{sid}: unknown step {kind}")
        print(f"[PASS] {sid} {decision}" + (f" {code}" if code else ""))
    equal(operations,expected_operations,"shared committed operation coverage")
    equal(observed_balances,expected_balances,"worked example independently replayed balance sequence")
    equal(rejected,expected_rejections,"shared denial coverage")
    final = fixture["expected_final"]
    equal(counts, {k:final[k] for k in counts},"shared counters")
    equal(counts, {"committed_events":7,"rejected_proposals":2,"controller_revalidations":1},"required counts")
    equal(ledger.s,final["snapshot"],"final snapshot")
    equal(ledger.task_map("state"),final["task_states"],"final task states")
    equal(ledger.task_map("used"),final["task_cumulative_consumption_mj"],"final task costs")
    equal(ledger.task_map("attempts"),final["task_attempts_used"],"final attempts")
    equal(ledger.task_map("permission"),{tid:False for tid in ledger.tasks},"final permissions")
    equal(final["accepted_results"],0,"no acceptance in this fixture")
    print("[PASS] shared-budget final balances and task counters")
    return by_revision,evidence_by_id


def validate_invalid(fixture, by_revision, evidence_by_id, ev):
    equal(fixture["schema_version"],"0.1.0","invalid version")
    equal(fixture["event_schema"],SCHEMA_PATH,"invalid event schema")
    equal(fixture["baseline_fixture"],SHARED_PATH,"baseline fixture")
    equal(fixture["profile"],"PHASE4_SIMULATED_RELEASE_ON_HOLD","invalid profile")
    cases = fixture["cases"]
    equal([c["case_id"] for c in cases],list(NEGATIVE_CODES),"required negative coverage")
    for case in cases:
        cid = case["case_id"]; baseline = case["baseline"]
        rev = integer(baseline["committed_revision"],cid+" baseline revision")
        require(rev in by_revision,f"{cid}: unknown baseline")
        ledger = copy.deepcopy(by_revision[rev])
        if "setup_event" in baseline:
            decision,code,_ = expected_denial(lambda: ledger.apply(baseline["setup_event"],baseline["setup_evidence"]))
            equal((decision,code),("COMMIT",None),cid+" setup")
            equal(ledger.task_map("permission"),baseline["setup_controller_effect"]["ordinary_permission"],cid+" setup permissions")
        before = ledger.fingerprint()
        e = case["proposal"]
        required_code = NEGATIVE_CODES[cid]
        schema_invalid = schema_error(ev,e) is not None
        expected_layer = "SCHEMA" if required_code == "SCHEMA_INVALID" else ("IDEMPOTENCY" if cid == "IL-13" else "SEMANTIC")
        equal(case["validation_layer"],expected_layer,cid+" layer")
        equal(schema_invalid,expected_layer == "SCHEMA",cid+" schema isolation")
        proof = case.get("proposal_evidence",evidence_by_id.get(e["event_id"]))
        decision,code,guards = expected_denial(lambda: ledger.apply(e,proof))
        required_decision = "RETURN_ORIGINAL_DECISION" if cid == "IL-13" else "DENY"
        equal((decision,code),(required_decision,required_code),cid+" derived verdict")
        equal(case["expected_decision"],decision,cid+" fixture verdict")
        equal(case["expected_violation_code"],code,cid+" fixture code")
        if "expected_guard_failures" in case:
            equal(list(guards),case["expected_guard_failures"],cid+" multiple guards")
        equal(ledger.fingerprint(),before,cid+" denial/retry changed authoritative state")
        equal(case["expected_ledger_effect"],dict(
            new_commits=0,revision_after=ledger.s["revision"],battery_delta_mj=0,
            reserve_delta_mj=0,allocation_delta_mj=0,task_cumulative_consumption_delta_mj=0,
            ordinary_permission_change=False,snapshot_unchanged=True),cid+" expected effects")
        print(f"[PASS] {cid} {decision}" + (f" {code}" if code else ""))


def validate_reconciliation(fixture, ev, sv):
    equal(fixture["schema_version"], "0.1.0", "reconciliation version")
    equal(fixture["event_schema"], SCHEMA_PATH, "reconciliation schema")
    equal(fixture["profile"], "PHASE4_SIMULATED_RELEASE_ON_HOLD", "reconciliation profile")
    ledger = Ledger(fixture, ev, sv)
    steps = fixture["steps"]
    equal([s["step_id"] for s in steps], [f"er-{i:02d}" for i in range(1,19)], "required reconciliation steps")
    # Fixed scenario contract: these are independent test requirements, not the
    # supplied expected-decision fields.
    commit_steps = {
        "er-01": ("RESERVE", 400), "er-02": ("CONSUME", 100),
        "er-03": ("SAFETY_CONSUME", 50), "er-04": ("CHARGE", 100),
        "er-05": ("RESERVE_INCREASE", 100), "er-06": ("RESERVE_DECREASE", 50),
        "er-07": ("MARK_UNCERTAIN", 0), "er-11": ("CHARGE", 100),
        "er-14": ("RECONCILIATION_CONFIRMED", 0), "er-17": ("CONSUME", 50),
        "er-18": ("RELEASE", 250),
    }
    denial_steps = {
        "er-08": ("RESERVE", "UNCERTAIN_ACCOUNTING"),
        "er-09": ("DISPATCH", "UNCERTAIN_ACCOUNTING"),
        "er-10": ("ESCALATE_MODE", "UNCERTAIN_ACCOUNTING"),
        "er-12": ("RECONCILIATION_CONFIRMED", "INVALID_RECONCILIATION_AUTHORIZATION"),
        "er-13": ("RECONCILIATION_CONFIRMED", "RECONCILIATION_INCOMPLETE"),
        "er-15": ("DISPATCH", "ORDINARY_PERMISSION_REVOKED"),
    }
    counts = dict(committed_events=0, rejected_proposals=0, controller_revalidations=0)
    observed = []
    for step in steps:
        sid, kind = step["step_id"], step["kind"]
        if sid in commit_steps:
            equal(kind, "COMMITTED_EVENT", sid+" kind")
            e, proof = step["event"], step["evidence"]
            equal((e["operation"],e["amount_mj"]), commit_steps[sid], sid+" required operation")
            before = copy.deepcopy(ledger.s)
            permissions_before = ledger.task_map("permission")
            attempts_before = ledger.task_map("attempts")
            used_before = ledger.task_map("used")
            latch_before = ledger.ctrl["emergency_latched"]
            decision, code, _ = expected_denial(lambda: ledger.apply(e, proof))
            equal((decision,code), ("COMMIT",None), sid)
            equal(step["expected_decision"], decision, sid+" fixture decision")
            ledger.check_controller(step["expected_controller"])
            if e["operation"] in {"CHARGE","SAFETY_CONSUME","RESERVE_INCREASE","RESERVE_DECREASE","MARK_UNCERTAIN","RECONCILIATION_CONFIRMED"}:
                equal(ledger.s["allocations"], before["allocations"], sid+" ordinary allocations unchanged")
                equal(ledger.task_map("attempts"), attempts_before, sid+" attempts unchanged")
                equal(ledger.task_map("used"), used_before, sid+" cumulative ordinary consumption unchanged")
                equal(ledger.ctrl["emergency_latched"], latch_before, sid+" latch unchanged")
            if e["operation"] == "CHARGE":
                equal(ledger.s["accounting_status"],before["accounting_status"],sid+" charge cannot reconcile")
                equal(ledger.task_map("permission"),permissions_before,sid+" charge cannot grant execution")
            if e["operation"] == "RECONCILIATION_CONFIRMED":
                equal(ledger.s["battery_energy_mj"],before["battery_energy_mj"],sid+" no battery adjustment")
                equal(ledger.s["safety_reserve_mj"],before["safety_reserve_mj"],sid+" no reserve adjustment")
                equal(ledger.task_map("permission"),permissions_before,sid+" no automatic execution")
            observed.append(tuple(ledger.s[k] for k in (
                "battery_energy_mj","safety_reserve_mj","committed_mj","available_mj","accounting_status")))
            counts["committed_events"] += 1
        elif sid in denial_steps:
            equal(kind,"REJECTED_PROPOSAL",sid+" kind")
            q=step["proposal"]
            operation,required_code=denial_steps[sid]
            equal(q["operation"],operation,sid+" required operation")
            if operation == "ESCALATE_MODE":
                equal((q["mode_before"],q["mode_after"]), ("NORMAL","HIGH_POWER"), sid+" adjacent upward edge")
                equal(q["mode_before"], ledger.ctrl["operating_mode"], sid+" current mode")
                for key in ("hysteresis_satisfied","continuous_dwell_satisfied","other_transition_guards_satisfied"):
                    equal(q[key], True, sid+" isolated accounting guard "+key)
            before = ledger.fingerprint()
            decision, code, _ = expected_denial(lambda: ledger.propose_uncommitted(q,step.get("evidence")))
            equal((decision,code),("DENY",required_code),sid+" derived verdict")
            equal(step["expected_decision"],decision,sid+" fixture verdict")
            equal(step["expected_violation_code"],code,sid+" fixture code")
            equal(ledger.fingerprint(),before,sid+" no authoritative mutation")
            equal(ledger.s,step["expected_snapshot"],sid+" snapshot")
            equal(step["expected_permission_change"],False,sid+" permission")
            counts["rejected_proposals"] += 1
        else:
            equal(sid,"er-16","required control revalidation")
            equal(kind,"CONTROL_REVALIDATION",sid+" kind")
            before = copy.deepcopy(ledger.s)
            decision, code, _ = expected_denial(lambda: ledger.revalidate(step["inputs"]))
            equal((decision,code),("PERMIT_EXISTING_ALLOCATION",None),sid)
            equal(step["expected_decision"],decision,sid+" fixture verdict")
            equal(ledger.s,before,sid+" no ledger change")
            equal(ledger.s,step["expected_snapshot"],sid+" snapshot")
            ledger.check_controller(step["expected_controller"])
            counts["controller_revalidations"]+=1
        print(f"[PASS] {sid} {decision}" + (f" {code}" if code else ""))
    equal(observed, [
        (1000,200,400,400,"RECONCILED"), (900,200,300,400,"RECONCILED"),
        (850,150,300,400,"RECONCILED"), (950,150,300,500,"RECONCILED"),
        (950,250,300,400,"RECONCILED"), (950,200,300,450,"RECONCILED"),
        (950,200,300,450,"UNCERTAIN"), (1050,200,300,550,"UNCERTAIN"),
        (1050,200,300,550,"RECONCILED"), (1000,200,250,550,"RECONCILED"),
        (1000,200,0,800,"RECONCILED"),
    ],"reconciliation independently replayed balance sequence")
    final = fixture["expected_final"]
    equal(counts,{"committed_events":11,"rejected_proposals":6,"controller_revalidations":1},"required reconciliation counts")
    equal(counts,{k:final[k] for k in counts},"fixture counters")
    equal(ledger.s,final["snapshot"],"reconciliation final snapshot")
    equal(ledger.task_map("state"),final["task_states"],"reconciliation task states")
    equal(ledger.task_map("used"),final["task_cumulative_consumption_mj"],"reconciliation task costs")
    equal(ledger.task_map("attempts"),final["task_attempts_used"],"reconciliation task attempts")
    equal(ledger.task_map("permission"),{tid:False for tid in ledger.tasks},"final permissions")
    equal(ledger.safety_consumed_mj,50,"required safety consumption")
    equal(ledger.safety_consumed_mj,final["safety_consumed_mj"],"fixture safety consumption")
    equal(ledger.charged_mj,200,"required charge total")
    equal(ledger.charged_mj,final["charged_mj"],"fixture charge total")
    equal(ledger.uncertain_observation_ref,None,"uncertainty resolved")
    equal(final["accepted_results"],0,"no acceptance in this fixture")
    print("[PASS] reconciliation final balances, protected reserve, and permissions")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path(__file__).resolve().parent.parent,
                        help="RBA repository root (default: parent of scripts)")
    parser.add_argument("--require-complete",action="store_true",help="fail if any of P4-01..25 remain incomplete")
    args = parser.parse_args(argv)
    print("RBA v0.1.0 - Phase 4 scoped accounting validation")
    try:
        for name in REQUIRED:
            path = args.root/name
            require(path.is_file() and path.stat().st_size>0,f"required file missing or empty: {name}")
            print(f"[PASS] File: {name}")
        schema = read_json(args.root/SCHEMA_PATH)
        Draft202012Validator.check_schema(schema)
        ev = StrictValidator(schema,format_checker=FORMATS)
        sv = StrictValidator({"$ref":"#/$defs/snapshot","$defs":schema["$defs"]},format_checker=FORMATS)
        print("[PASS] Draft 2020-12 schema")
        shared = read_json(args.root/SHARED_PATH)
        invalid = read_json(args.root/INVALID_PATH)
        baselines,proofs = validate_shared(shared,ev,sv)
        validate_invalid(invalid,baselines,proofs,ev)
        reconciliation = read_json(args.root/RECONCILIATION_PATH)
        validate_reconciliation(reconciliation,ev,sv)
        print("[PASS] Scoped accounting fixtures: 10 shared steps + 18 independent ledger cases + 18 reconciliation steps")
        print("[COVERED] " + ", ".join(sorted(COVERED)))
        print("[PARTIAL] " + ", ".join(sorted(PARTIAL)))
        print("[PENDING] " + ", ".join(sorted(ALL_CASES - COVERED - PARTIAL)))
        print(f"[COVERAGE] {len(COVERED)}/{len(ALL_CASES)} case contracts exercised fully within this simulation; "
              "cross-state and production conformance not established")
        if args.require_complete:
            require(COVERED == ALL_CASES, "full Phase 4 coverage incomplete")
        print("[RESULT] PASS (scoped validation only; Phase 4 NOT complete)")
        return 0
    except (ValidationFailure, Denied, OSError, ValueError, TypeError, KeyError, IndexError) as error:
        print(f"[FAIL] {type(error).__name__}: {error}",file=sys.stderr)
        return 1
    except Exception as error:
        print(f"[FAIL] unexpected {type(error).__name__}: {error}",file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
