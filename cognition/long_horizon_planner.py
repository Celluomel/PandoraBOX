"""
cognition/long_horizon_planner.py  (v61)

Generates concrete action sequences toward aspirations.
Uses WSDM + CausalMechanismModel as transition function.

Unlike TemporalProjection (archetype selection over 20 interactions),
the LongHorizonPlanner:
    - Sequences specific action types step-by-step
    - Reserves resources for later steps before spending them
    - Revises the plan when early steps produce unexpected outcomes
    - Uses causal signatures to choose the *right* action given current context

Plan structure:
    Plan(
        aspiration_domain: str,
        steps: [PlanStep(action_type, expected_cost, expected_world_gain)],
        resource_reservation: Dict[str, float],  # energy held back
        revision_trigger: float,  # deviation that triggers replanning
        horizon: int,  # interactions
    )

Planning algorithm (simplified STRIPS-style):
    1. Goal state: aspiration.state_desired (target tension reduction)
    2. Current state: full 8-dim context from WSDM
    3. Available operators: action types with causal signatures
    4. For each step in horizon:
           Select action_type that maximises:
               world_gain * causal_relevance[user_trust] * trust_context
               - cost * causal_relevance[cognitive_energy]
           Reserve resources: don't spend below RESOURCE_FLOOR
           Add step to plan
    5. If actual outcome deviates > revision_trigger from expected: replan

Resource reservation: before executing any plan step, the planner
checks whether proceeding would leave enough resources for later steps.
If a deep_reasoning step in position 3 would drain cognitive_energy
below what position 5 (also deep_reasoning) needs, the planner either
reorders the steps or inserts a social/emergent step to allow recovery.
This is the architectural feature that TemporalProjection lacks.
"""

from __future__ import annotations
import json, logging, math, re, threading, time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from managers.settings_manager import get_persona_name

logger = logging.getLogger(__name__)

PLAN_EVERY_N     = 70     # slow cycles between planning passes
AUTONOMOUS_ACTION_EVERY_N = 10  # avoid draining resources on successive internal cycles
HORIZON          = 30     # interactions
PLANNER_MODEL_VERSION = 2
RESOURCE_FLOOR   = 0.22   # minimum cognitive_energy before inserting recovery step
REVISION_TRIGGER = 0.25   # deviation fraction that triggers replanning
SAVE_PATH        = "data/persona/long_horizon_plans.json"
STATUS_PLAN_LIMIT = 20    # dashboard needs current plans, not the full archive



@dataclass
class PlanStep:
    sequence:      int
    action_type:   str
    expected_cost: float          # cognitive_energy delta
    expected_gain: float          # world_delta (trust proxy)
    recovery_step: bool = False   # True if inserted for resource recovery
    operation:      str = "self_question"
    status:         str = "pending"
    attempts:       int = 0
    result:         str = ""
    execution_id:   str = ""
    cycle_id:       Optional[int] = None
    observed_at:    float = 0.0
    effect_measured: bool = False
    pending_execution_id: str = ""
    pending_cycle_id: Optional[int] = None
    output_ref: str = ""             # bounded opaque ref to this step's persisted output
    consumed_output_ref: str = ""     # bounded opaque ref consumed from prior step


@dataclass
class Plan:
    aspiration_domain: str
    steps:             List[PlanStep]
    resource_reserve:  float         # energy floor maintained
    revision_trigger:  float
    horizon:           int
    created_at:        float = field(default_factory=time.time)
    last_revised:      float = field(default_factory=time.time)
    steps_completed:   int   = 0
    outcome_deviations: List[float] = field(default_factory=list)
    objective:         str = ""
    source:            str = "aspiration"
    source_id:         str = ""
    success_criteria:  str = "Generate and verify the planned cognitive steps"
    status:            str = "active"
    reasoning_episode_id: str = ""
    planning_cycle_id: Optional[int] = None
    goal_source_cycle_id: Optional[int] = None
    source_turn_id: str = ""
    decision_rationale:   str = ""
    reasoning_confidence: float = 0.0
    uncertainties:        List[str] = field(default_factory=list)
    current_decision:     str = ""
    decision_revision:    int = 0
    decision_updated_at:  float = 0.0
    last_outcome:         Dict[str, Any] = field(default_factory=dict)
    unverified_legacy_claims: List[Dict[str, Any]] = field(default_factory=list)
    superseded_steps: List[Dict[str, Any]] = field(default_factory=list)
    planning_model_version: int = PLANNER_MODEL_VERSION


class LongHorizonPlanner:
    def __init__(self, organism: Any, ai_system: Any, path: str = SAVE_PATH):
        self._organism = organism
        self._ai       = ai_system
        self._path     = self._resolve_path(path)
        # Plan transitions and their persisted receipts must be serialized.
        # RLock is required because transition helpers call current_step() and
        # _save(), which share this same state lock.
        self._lock     = threading.RLock()
        # Background planning can call the LLM and take longer than one slow
        # cycle. Keep an explicit reservation so the loop cannot enqueue the
        # same work on every tick while the first worker is still running.
        self._jobs_lock = threading.Lock()
        self._pending_goal_plan_ids: set[str] = set()
        self._aspiration_plan_pending = False
        self._aspiration_action_executor = None
        self._plans:   Dict[str, Plan] = {}
        self._reasoner = None
        self._self_report_grounding_until = 0.0
        self._load()
        self._synchronize_goal_plans()
        active_count = sum(
            1 for plan in self._plans.values() if plan.status == "active"
        )
        logger.info(
            "[LongHorizonPlanner] Init — %d active plans (%d stored)",
            active_count,
            len(self._plans),
        )

    @staticmethod
    def _resolve_path(path: str) -> Path:
        """Keep independent persona processes from overwriting one plan file."""
        if path != SAVE_PATH:
            return Path(path)
        persona = re.sub(r"[^a-z0-9]+", "_", get_persona_name().lower()).strip("_") or "lumina"
        scoped = Path("data/persona") / f"long_horizon_plans_{persona}.json"
        legacy = Path(path)
        if persona == "lumina" and not scoped.exists() and legacy.exists():
            try:
                scoped.write_text(legacy.read_text(encoding="utf-8"), encoding="utf-8")
                logger.info("[LongHorizonPlanner] migrated legacy plan store to %s", scoped)
            except Exception as exc:
                logger.warning("[LongHorizonPlanner] plan store migration failed: %s", exc)
        return scoped

    def tick(self, slow_cycle: int) -> Dict[str, Any]:
        synchronized = self._synchronize_goal_plans()
        # Aspiration plans must remain autonomous.  A recovery step labelled
        # ``social`` is an internal perspective-taking/prosociality probe, not
        # a request to wait indefinitely for a user message.  Execute it from
        # the background planner and use a real chat turn only as additional
        # evidence when one happens to be available.
        autonomous_action = None
        if (slow_cycle % AUTONOMOUS_ACTION_EVERY_N == 0
                or self._has_unexecutable_current_aspiration_step()):
            autonomous_action = self._execute_autonomous_social_step(cycle_id=slow_cycle)
        else:
            autonomous_action = {"outcome_status": "cadence_deferred"}
        # Goal plans used to be created only as a side effect of the action
        # executor selecting a goal. That made autonomous goals invisible to
        # planning until after an action had already happened. Prepare the
        # highest-priority live goal in the background so the chain is visible
        # and persistent even between user turns.
        goal_engine = self._goal_engine()
        goal_plans_scheduled = 0
        goal_plans_pending = 0
        goal_plan_schedule_status = "not_needed"
        if goal_engine is not None:
            try:
                active_goals = goal_engine.get_active_goals(min_activation=0.10) or []
                missing = [
                    goal for goal in active_goals[:2]
                    if f"goal:{getattr(goal, 'id', '')}" not in self._plans
                ]
                reserved: List[Any] = []
                with self._jobs_lock:
                    for goal in missing:
                        goal_id = str(getattr(goal, "id", ""))
                        if goal_id and goal_id not in self._pending_goal_plan_ids:
                            self._pending_goal_plan_ids.add(goal_id)
                            reserved.append(goal)
                    goal_plans_scheduled = len(reserved)
                    goal_plans_pending = len(self._pending_goal_plan_ids)
                if reserved:
                    goal_plan_schedule_status = "schedule_failed"
                    worker = threading.Thread(
                        target=self._prepare_goal_plans_job,
                        args=(reserved, slow_cycle), daemon=True, name="lhp-goal-plan",
                    )
                    try:
                        worker.start()
                        goal_plans_scheduled = len(reserved)
                        goal_plan_schedule_status = "scheduled"
                    except Exception:
                        with self._jobs_lock:
                            self._pending_goal_plan_ids.difference_update(
                                str(getattr(goal, "id", "")) for goal in reserved
                            )
                            goal_plans_pending = len(self._pending_goal_plan_ids)
                        raise
                elif missing:
                    goal_plan_schedule_status = "already_pending"
                goal_plans_pending = len(self._pending_goal_plan_ids)
            except Exception as exc:
                logger.debug("[LongHorizonPlanner] goal plan preparation unavailable: %s", exc)
                goal_plan_schedule_status = f"schedule_failed:{type(exc).__name__}"
        has_aspiration_plan = any(
            plan.source == "aspiration" and plan.status == "active"
            for plan in self._plans.values()
        )
        has_stale_aspiration_plan = any(
            plan.source == "aspiration"
            and plan.status == "active"
            and plan.planning_model_version < PLANNER_MODEL_VERSION
            for plan in self._plans.values()
        )
        # Bootstrap an empty/legacy store immediately. Once an aspiration plan
        # exists, retain the deliberately slow planning cadence. A persisted
        # plan from an obsolete model is the exception: refresh it on the next
        # normal tick rather than leaving its old behavior active for 70 cycles.
        cadence_due = (
            not has_aspiration_plan
            or has_stale_aspiration_plan
            or slow_cycle % PLAN_EVERY_N == 0
        )
        aspiration_status = "cadence_deferred"
        if not cadence_due:
            aspiration_status = "cadence_deferred"
        else:
            with self._jobs_lock:
                already_pending = self._aspiration_plan_pending
                if not already_pending:
                    self._aspiration_plan_pending = True
            if already_pending:
                aspiration_status = "already_pending"
            else:
                worker = threading.Thread(
                    target=self._run_planning_job,
                    args=(slow_cycle,), daemon=True, name="lhp-plan",
                )
                try:
                    worker.start()
                    aspiration_status = "scheduled"
                except Exception as exc:
                    with self._jobs_lock:
                        self._aspiration_plan_pending = False
                    aspiration_status = f"schedule_failed:{type(exc).__name__}"

        return {
            "cycle": int(slow_cycle),
            "outcome_status": "completed",
            "goal_plans_synchronized": int(synchronized),
            "goal_plans_scheduled": goal_plans_scheduled,
            "goal_plans_pending": goal_plans_pending,
            "goal_plan_schedule_status": goal_plan_schedule_status,
            "aspiration_planning": aspiration_status,
            "aspiration_plan_exists": has_aspiration_plan,
            "aspiration_plan_model_refresh_due": has_stale_aspiration_plan,
            "aspiration_action": autonomous_action,
        }

    def _prepare_goal_plans_job(
        self, goals: List[Any], planning_cycle_id: Optional[int] = None,
    ) -> None:
        goal_ids = [str(getattr(goal, "id", "")) for goal in goals]
        try:
            self._prepare_goal_plans(goals, planning_cycle_id=planning_cycle_id)
        finally:
            with self._jobs_lock:
                self._pending_goal_plan_ids.difference_update(goal_ids)

    def _run_planning_job(self, slow_cycle: int) -> None:
        try:
            self._run()
        finally:
            with self._jobs_lock:
                self._aspiration_plan_pending = False

    def _refresh_aspiration_plan_model(self, aspiration: Any, plan: Plan) -> bool:
        """Rebuild only a stale plan's pending suffix and retain its evidence."""
        if (
            plan.source != "aspiration"
            or plan.status != "active"
            or plan.planning_model_version >= PLANNER_MODEL_VERSION
        ):
            return False

        replacement = self._build_plan(aspiration)
        now = time.time()
        completed_count = max(0, min(plan.steps_completed, len(plan.steps)))
        superseded_reason = (
            "no_modeled_operator_consequence"
            if replacement is None or not replacement.steps
            else "planner_model_state_simulation_updated"
        )
        archived_suffix = []
        for step in plan.steps[completed_count:]:
            archived = asdict(step)
            archived["superseded_reason"] = superseded_reason
            archived["superseded_at"] = now
            archived_suffix.append(archived)

        if replacement is None or not replacement.steps:
            with self._lock:
                # Do not keep executing an obsolete pending suffix when the
                # current model has no positive, supported consequence for
                # any admissible operator. Preserve completed receipts and
                # archive only the steps that no longer have a model.
                current = self._plans.get(plan.aspiration_domain)
                if current is not plan or current.steps_completed != completed_count:
                    return False
                plan.steps = list(plan.steps[:completed_count])
                plan.steps_completed = completed_count
                plan.horizon = len(plan.steps)
                plan.status = "blocked"
                plan.planning_model_version = PLANNER_MODEL_VERSION
                plan.last_revised = now
                plan.decision_revision += 1
                plan.decision_updated_at = now
                plan.superseded_steps = (
                    list(plan.superseded_steps or []) + archived_suffix
                )[-120:]
                plan.current_decision = (
                    "Blocked stale aspiration plan: no admissible operator has a "
                    "positive finite predicted consequence. Completed receipts "
                    f"were preserved ({completed_count}); pending steps were archived "
                    f"({len(archived_suffix)})."
                )
                self._save()
            logger.warning(
                "[LongHorizonPlanner] blocked stale aspiration plan domain=%s; "
                "no modeled operator consequence; preserved=%d archived=%d",
                plan.aspiration_domain,
                completed_count,
                len(archived_suffix),
            )
            self._broadcast(
                "long_horizon_planner.blocked",
                f"[PlanBlocked] domain={plan.aspiration_domain}; "
                "reason=no_modeled_operator_consequence; "
                f"preserved={completed_count}; archived={len(archived_suffix)}",
                0.62,
            )
            return True

        remaining_slots = max(1, len(plan.steps) - completed_count)
        replacement.steps = (
            list(plan.steps[:completed_count])
            + list(replacement.steps[:remaining_slots])
        )
        for sequence, step in enumerate(replacement.steps):
            step.sequence = sequence
        replacement.steps_completed = completed_count
        replacement.horizon = len(replacement.steps)
        replacement.created_at = plan.created_at
        replacement.last_revised = now
        replacement.decision_revision = plan.decision_revision + 1
        replacement.decision_updated_at = now
        replacement.last_outcome = dict(plan.last_outcome or {})
        replacement.outcome_deviations = list(plan.outcome_deviations or [])
        replacement.superseded_steps = (
            list(plan.superseded_steps or []) + archived_suffix
        )[-120:]
        replacement.reasoning_episode_id = plan.reasoning_episode_id
        replacement.planning_cycle_id = plan.planning_cycle_id
        replacement.goal_source_cycle_id = plan.goal_source_cycle_id
        replacement.source_turn_id = plan.source_turn_id
        replacement.current_decision = (
            "Rebuilt the pending suffix with stateful predicted context; "
            f"preserved {completed_count} completed step(s) and archived "
            f"{len(archived_suffix)} superseded step(s)."
        )
        with self._lock:
            # Do not overwrite a plan that advanced while its replacement was
            # being computed in the background.
            current = self._plans.get(plan.aspiration_domain)
            if current is not plan or current.steps_completed != completed_count:
                return False
            self._plans[plan.aspiration_domain] = replacement
            self._save()
        next_operation = (
            replacement.steps[completed_count].operation
            if completed_count < len(replacement.steps) else "none"
        )
        self._broadcast(
            "long_horizon_planner.revision",
            f"[PlanRevised] domain={plan.aspiration_domain}; "
            f"reason=planner_model_v{PLANNER_MODEL_VERSION}; "
            f"preserved={completed_count}; archived={len(archived_suffix)}; "
            f"next={next_operation}",
            0.62,
        )
        return True

    def _execute_autonomous_social_step(
        self, cycle_id: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Dispatch supported private cognitive aspiration steps with receipts.

        This deliberately supports only memory recall and self-question: both
        are internal operators already implemented by GoalActionExecutor.
        User questions, web search, bisociation and the legacy social probe
        remain non-executable here and must never be reported as completed.
        """
        asp = getattr(self._organism, "aspirational_self", None)
        if not asp:
            return {"outcome_status": "unavailable", "reason_code": "aspirational_self_missing"}
        candidates: List[Tuple[float, str, PlanStep]] = []
        for domain, plan in self._plans.items():
            if plan.source != "aspiration" or plan.status != "active":
                continue
            step = self.current_step(domain)
            retry_unverified_read = bool(
                step is not None
                and step.status == "unverified"
                and step.operation == "memory_recall"
                and not str(step.execution_id or "").strip()
                and not str(step.result or "").strip()
                and not step.pending_execution_id
            )
            if step is None or (step.status != "pending" and not retry_unverified_read):
                continue
            aspiration = next(
                (item for item in asp.aspirations.values()
                 if getattr(item, "domain", None) == domain),
                None,
            )
            candidates.append((float(getattr(aspiration, "tension", 0.0)), domain, step))
        if not candidates:
            for domain, plan in self._plans.items():
                if plan.source != "aspiration" or plan.status != "active":
                    continue
                step = self.current_step(domain)
                if step is None or step.status not in {"unsupported", "unavailable"}:
                    continue
                return self._replan_unexecutable_current_step(domain, step, cycle_id)
            return {"outcome_status": "no_pending_step"}

        _, domain, step = max(candidates, key=lambda item: item[0])
        if step.operation == "user_question":
            # Asking the user is not an autonomous cognitive action. Leave it
            # pending for a future user-facing interaction path.
            step.status = "awaiting_user"
            plan = self._plans[domain]
            plan.current_decision = (
                "user_question requires a user-facing interaction; no question "
                "was sent from the autonomous loop and progress is unchanged."
            )
            plan.decision_updated_at = time.time()
            self._save()
            return {
                "outcome_status": "awaiting_user",
                "operation": step.operation,
                "execution_dispatched": False,
            }
        if step.operation in {"memory_recall", "self_question"}:
            try:
                executor = self._aspiration_action_executor
                if executor is None:
                    from cognition.goal_action_executor import GoalActionExecutor
                    executor = GoalActionExecutor(self._organism)
                    self._aspiration_action_executor = executor
                result = executor.dispatch_autonomous_plan_step(
                    self,
                    aspiration_domain=domain,
                    objective=self._plans[domain].objective,
                    operation=step.operation,
                    expected_step_index=self._plans[domain].steps_completed,
                    cycle_id=cycle_id,
                )
                if result.get("outcome_status") == "dispatched":
                    return result
                if result.get("outcome_status") == "not_dispatched":
                    logger.debug(
                        "[LongHorizonPlanner] aspiration dispatch deferred (%s)",
                        result.get("reason_code", "unknown"),
                    )
                    return result
            except Exception as exc:
                logger.warning(
                    "[LongHorizonPlanner] aspiration operator dispatch failed: %s",
                    type(exc).__name__,
                )
                return {
                    "outcome_status": "dispatch_error",
                    "reason_code": type(exc).__name__,
                    "execution_dispatched": False,
                }

        if step.operation != "social_probe":
            # Keep an unsupported operation visible as a capability gap. Do
            # not turn a missing executor into failed or completed progress.
            step.status = "unsupported"
            step.result = f"No autonomous executor is registered for {step.operation}."
            plan = self._plans[domain]
            plan.current_decision = (
                f"{step.operation} is not executable by the autonomous planner; "
                "the step remains incomplete and no effect is claimed."
            )
            plan.last_outcome = {
                "operation": step.operation,
                "success": None,
                "status": "unsupported",
                "result": step.result,
                "effect_measured": False,
                "observed_at": time.time(),
            }
            plan.decision_updated_at = plan.last_outcome["observed_at"]
            self._save()
            return self._replan_unexecutable_current_step(domain, step, cycle_id)

        plan = self._plans[domain]
        step.status = "unavailable"
        step.result = "No executor is registered for social_probe; no effect was measured."
        plan.current_decision = (
            "social_probe is unavailable: no cognitive operator executed it; "
            "the step remains incomplete and no recovery effect is claimed."
        )
        plan.decision_updated_at = time.time()
        plan.last_outcome = {
            "operation": step.operation,
            "success": False,
            "status": "unavailable",
            "result": step.result,
            "observed_at": plan.decision_updated_at,
            "effect_measured": False,
        }
        self._save()
        return self._replan_unexecutable_current_step(domain, step, cycle_id)

    def _prepare_goal_plans(
        self, goals: List[Any], planning_cycle_id: Optional[int] = None,
    ) -> None:
        """Materialize autonomous goal plans without holding the slow-loop lock."""
        for goal in goals:
            try:
                self.ensure_goal_plan(goal, planning_cycle_id=planning_cycle_id)
            except Exception as exc:
                logger.debug(
                    "[LongHorizonPlanner] could not prepare plan for %s: %s",
                    getattr(goal, "topic", "goal"), exc,
                )

    def _has_unexecutable_current_aspiration_step(self) -> bool:
        """Whether a terminally unsupported operator needs immediate replanning."""
        supported = self._autonomous_plan_operators()
        with self._lock:
            for plan in self._plans.values():
                if plan.source != "aspiration" or plan.status != "active":
                    continue
                index = int(plan.steps_completed)
                if index >= len(plan.steps):
                    continue
                step = plan.steps[index]
                if step.operation == "user_question":
                    continue
                if (step.status in {"unsupported", "unavailable"}
                        or step.operation not in supported):
                    return True
        return False

    @staticmethod
    def _autonomous_plan_operators() -> frozenset[str]:
        from cognition.goal_action_executor import GoalActionExecutor
        return GoalActionExecutor.AUTONOMOUS_PLAN_OPERATORS

    def _replan_unexecutable_current_step(
        self, domain: str, step: PlanStep, cycle_id: Optional[int],
    ) -> Dict[str, Any]:
        """Replace an unexecutable plan suffix while preserving it as evidence."""
        aspiration_self = getattr(self._organism, "aspirational_self", None)
        aspirations = getattr(aspiration_self, "aspirations", {}) if aspiration_self else {}
        aspiration = next(
            (item for item in aspirations.values()
             if getattr(item, "domain", None) == domain),
            None,
        )
        if aspiration is None:
            return {
                "outcome_status": "blocked_unexecutable_step",
                "reason_code": "aspiration_source_unavailable",
                "operation": step.operation,
                "execution_dispatched": False,
            }

        replacement = self._build_plan(aspiration)
        if replacement is None or not replacement.steps:
            return {
                "outcome_status": "blocked_unexecutable_step",
                "reason_code": "no_supported_plan_under_current_resources",
                "operation": step.operation,
                "execution_dispatched": False,
            }

        supported = self._autonomous_plan_operators()
        replacement_steps = [
            item for item in replacement.steps if item.operation in supported
        ]
        if not replacement_steps:
            return {
                "outcome_status": "blocked_unexecutable_step",
                "reason_code": "planner_produced_no_executable_operator",
                "operation": step.operation,
                "execution_dispatched": False,
            }

        now = time.time()
        with self._lock:
            plan = self._plans.get(domain)
            index = int(plan.steps_completed) if plan is not None else -1
            if (plan is None or plan.source != "aspiration" or plan.status != "active"
                    or index >= len(plan.steps)
                    or plan.steps[index] is not step
                    or step.status not in {"unsupported", "unavailable"}):
                return {
                    "outcome_status": "not_dispatched",
                    "reason_code": "plan_changed_before_replanning",
                    "execution_dispatched": False,
                }

            displaced = []
            for old_step in plan.steps[index:]:
                record = asdict(old_step)
                record.update({
                    "superseded_at": now,
                    "superseded_cycle_id": cycle_id,
                    "superseded_reason": "operator_unavailable_to_autonomous_executor",
                    "effect_measured": False,
                })
                displaced.append(record)
            plan.superseded_steps.extend(displaced)

            remaining_slots = max(1, len(plan.steps) - index)
            fresh_steps = replacement_steps[:remaining_slots]
            for offset, fresh_step in enumerate(fresh_steps, start=index):
                fresh_step.sequence = offset
            plan.steps = plan.steps[:index] + fresh_steps
            plan.steps_completed = index
            plan.horizon = len(plan.steps)
            plan.last_revised = now
            plan.decision_revision += 1
            plan.current_decision = (
                f"The unexecutable {step.operation} step and its remaining suffix were "
                "preserved as superseded evidence, not completed. The plan was rebuilt "
                "from operators supported by the autonomous executor."
            )
            plan.last_outcome = {
                "operation": step.operation,
                "success": None,
                "status": "superseded_unexecutable",
                "result": "No operator executed this step; it was retained in superseded_steps.",
                "effect_measured": False,
                "execution_id": step.execution_id or None,
                "cycle_id": cycle_id,
                "observed_at": now,
            }
            plan.decision_updated_at = now
            self._save()

        next_operation = fresh_steps[0].operation
        self._broadcast(
            "long_horizon_planner.revision",
            f"[PlanRevised] domain={domain}; unsupported={step.operation}; "
            f"next={next_operation}; prior_step_completed=false",
            0.62,
        )
        return {
            "outcome_status": "replanned_unexecutable_step",
            "superseded_operation": step.operation,
            "next_operation": next_operation,
            "superseded_step_count": len(displaced),
            "steps_completed": plan.steps_completed,
            "execution_dispatched": False,
            "effect_measured": False,
        }

    def current_step(self, aspiration_domain: str) -> Optional[PlanStep]:
        """Return the next planned step for a given aspiration."""
        with self._lock:
            plan = self._plans.get(aspiration_domain)
            if not plan: return None
            idx = plan.steps_completed
            if idx < len(plan.steps):
                return plan.steps[idx]
            return None

    def previous_completed_step_output(self, plan_key: str) -> Optional[Dict[str, Any]]:
        """Return a prior step's output reference for an explicitly chained operator."""
        with self._lock:
            plan = self._plans.get(str(plan_key or ""))
            if not plan or plan.steps_completed < 1:
                return None
            previous = plan.steps[plan.steps_completed - 1]
            if (
                previous.status != "completed"
                or previous.operation != "memory_recall"
            ):
                return None
            return {
                "operation": previous.operation,
                "output_ref": str(previous.output_ref)[:64],
                "execution_id": str(previous.execution_id or ""),
                "cycle_id": previous.cycle_id,
            }

    def ensure_goal_plan(
        self, goal: Any, *, planning_cycle_id: Optional[int] = None,
    ) -> Optional[Plan]:
        """Create or return the persistent intention plan for a live goal."""
        goal_id = str(getattr(goal, "id", ""))
        if not goal_id or str(getattr(goal, "status", "active")) != "active":
            return None
        key = f"goal:{goal_id}"
        plan = self._plans.get(key)
        if plan and plan.status == "active" and plan.steps_completed < len(plan.steps):
            return plan

        topic = str(getattr(goal, "topic", "") or "an unresolved goal")
        # Candidate capabilities do not depend on the language or vocabulary
        # used to describe a goal. IntentionReasoner ranks them semantically.
        operations = [
            "memory_recall",
            "self_question",
            "bisociative_hypothesis",
            "web_search",
            "user_question",
        ]
        episode = None
        try:
            reasoner = self._get_reasoner()
            episode = (
                reasoner.deliberate(
                    goal, operations, planning_cycle_id=planning_cycle_id,
                )
                if reasoner else None
            )
            if episode is not None:
                operations = episode.recommended_sequence
        except Exception as exc:
            logger.debug("[LongHorizonPlanner] intention reasoning unavailable: %s", exc)
        steps = [
            PlanStep(
                sequence=i,
                action_type=self._style_for_operation(operation),
                operation=operation,
                expected_cost=0.03 if operation in {"memory_recall", "user_question"} else 0.06,
                expected_gain=0.02 if operation == "memory_recall" else 0.05,
            )
            for i, operation in enumerate(operations)
        ]
        plan = Plan(
            aspiration_domain=key,
            steps=steps,
            resource_reserve=RESOURCE_FLOOR,
            revision_trigger=REVISION_TRIGGER,
            horizon=len(steps),
            objective=topic,
            source="goal",
            source_id=goal_id,
            planning_cycle_id=(
                episode.planning_cycle_id if episode is not None
                else planning_cycle_id
            ),
            goal_source_cycle_id=(
                episode.goal_source_cycle_id if episode is not None else None
            ),
            source_turn_id=(
                episode.source_turn_id if episode is not None else
                str(getattr(goal, "source_turn_id", "") or "")
            ),
            success_criteria=(
                str(getattr(goal, "success_criteria", "") or "").strip()
                or "A grounded insight or externally observable result is recorded"
            ),
            reasoning_episode_id=episode.id if episode else "",
            decision_rationale=episode.decision_rationale if episode else "",
            reasoning_confidence=episode.confidence if episode else 0.0,
            uncertainties=list(episode.uncertainties) if episode else [],
            current_decision=episode.decision_rationale if episode else "",
            decision_updated_at=time.time(),
        )
        with self._lock:
            self._plans[key] = plan
        self._save()
        logger.info(
            "[LongHorizonPlanner] Intention committed for goal %s: %s",
            goal_id, " -> ".join(operations),
        )
        self._broadcast(
            "long_horizon_planner",
            f"[PlanCommitted] goal='{topic[:60]}'; steps={' -> '.join(operations)}; "
            f"support_score_uncalibrated={plan.reasoning_confidence:.2f}",
            0.60,
        )
        return plan

    def next_action_for_goal(
        self, goal: Any, available: Optional[List[str]] = None, *,
        planning_cycle_id: Optional[int] = None,
    ) -> Optional[str]:
        plan = self.ensure_goal_plan(goal, planning_cycle_id=planning_cycle_id)
        if not plan:
            return None
        step = self.current_step(plan.aspiration_domain)
        if not step:
            return None
        if available is not None and step.operation not in available:
            return None
        return step.operation

    def reserve_goal_action_execution(
        self, goal_id: str, action_type: str, execution_id: str,
        cycle_id: Optional[int] = None,
    ) -> bool:
        """Bind a dispatched execution receipt to the exact current plan step."""
        key = f"goal:{goal_id}"
        execution_ref = str(execution_id or "").strip()
        if not execution_ref:
            return False
        with self._lock:
            plan = self._plans.get(key)
            if not plan or plan.status != "active":
                return False
            step = self.current_step(key)
            if not step or step.operation != action_type:
                return False
            # A later dispatch supersedes a stale in-flight receipt for this
            # step; only the most recently reserved execution may finalize it.
            step.pending_execution_id = execution_ref
            step.pending_cycle_id = cycle_id
            return True

    def reserve_autonomous_action_execution(
        self,
        aspiration_domain: str,
        operation: str,
        execution_id: str,
        *,
        expected_step_index: int,
        cycle_id: Optional[int] = None,
    ) -> bool:
        """Reserve one exact aspiration step before handing it to an executor."""
        execution_ref = str(execution_id or "").strip()
        with self._lock:
            plan = self._plans.get(aspiration_domain)
            if (
                not execution_ref or not plan or plan.source != "aspiration"
                or plan.status != "active"
                or expected_step_index != plan.steps_completed
                or expected_step_index >= len(plan.steps)
            ):
                return False
            step = plan.steps[expected_step_index]
            retry_unverified_read = (
                operation == "memory_recall"
                and step.status == "unverified"
                and not str(step.execution_id or "").strip()
                and not str(step.result or "").strip()
            )
            if (
                step.operation != operation
                or (step.status not in {"pending", "failed"} and not retry_unverified_read)
                or step.pending_execution_id
            ):
                return False
            step.pending_execution_id = execution_ref
            step.pending_cycle_id = cycle_id
            step.status = "dispatched"
            plan.current_decision = (
                f"{operation} dispatched for aspiration step {expected_step_index}; "
                "completion and objective effect are not yet verified."
            )
            plan.decision_updated_at = time.time()
            self._save()
            return True

    def release_autonomous_action_execution(
        self,
        aspiration_domain: str,
        execution_id: str,
        *,
        expected_step_index: int,
        reason: str,
    ) -> bool:
        """Release a dispatch that never reached an operator, without claiming failure."""
        with self._lock:
            plan = self._plans.get(aspiration_domain)
            if (
                not plan or expected_step_index != plan.steps_completed
                or expected_step_index >= len(plan.steps)
            ):
                return False
            step = plan.steps[expected_step_index]
            if step.pending_execution_id != str(execution_id or ""):
                return False
            step.pending_execution_id = ""
            step.pending_cycle_id = None
            step.status = "pending"
            plan.current_decision = (
                f"{step.operation} was not started ({str(reason)[:120]}); "
                "the step remains pending and progress is unchanged."
            )
            plan.decision_updated_at = time.time()
            self._save()
            return True

    def record_goal_action_outcome(
        self, goal_id: str, action_type: str, success: bool, result: str = "",
        *, execution_id: str = "", cycle_id: Optional[int] = None,
        output_ref: str = "", consumed_output_ref: str = "",
    ) -> None:
        """Serialize receipt validation, plan mutation, and persistence."""
        with self._lock:
            self._record_goal_action_outcome_locked(
                goal_id, action_type, success, result,
                execution_id=execution_id, cycle_id=cycle_id,
                output_ref=output_ref, consumed_output_ref=consumed_output_ref,
            )

    def _record_goal_action_outcome_locked(
        self, goal_id: str, action_type: str, success: bool, result: str = "",
        *, execution_id: str = "", cycle_id: Optional[int] = None,
        output_ref: str = "", consumed_output_ref: str = "",
    ) -> None:
        """Advance a goal intention only after the operation really completed."""
        key = f"goal:{goal_id}"
        result_text = str(result or "").strip()[:240]
        execution_ref = str(execution_id or "").strip()
        with self._lock:
            plan = self._plans.get(key)
            if not plan or plan.status != "active":
                return
            step = self.current_step(key)
            if not step or step.operation != action_type:
                return
            missing_execution_receipt = success and not execution_ref
            if not missing_execution_receipt and (
                not execution_ref
                or execution_ref != step.pending_execution_id
                or cycle_id != step.pending_cycle_id
            ):
                logger.warning(
                    "[LongHorizonPlanner] Rejected unbound or stale execution receipt "
                    "for goal %s operation %s",
                    goal_id, action_type,
                )
                return
            if not missing_execution_receipt:
                step.pending_execution_id = ""
                step.pending_cycle_id = None
        if success and (not execution_ref or not result_text):
            step.attempts += 1
            step.status = "unverified"
            step.result = result_text
            step.execution_id = execution_ref
            step.cycle_id = cycle_id
            step.observed_at = time.time()
            step.effect_measured = False
            plan.last_outcome = {
                "operation": action_type,
                "success": None,
                "status": "unverified",
                "result": result_text,
                "result_provided": bool(result_text),
                "effect_measured": False,
                "observed_at": step.observed_at,
                "execution_id": execution_ref or None,
                "cycle_id": cycle_id,
                "missing_evidence": [
                    field for field, present in (
                        ("execution_id", bool(execution_ref)),
                        ("result", bool(result_text)),
                    ) if not present
                ],
            }
            plan.current_decision = (
                f"{action_type} was not advanced: execution receipt and non-empty "
                "result are required; this attempt remains unverified."
            )
            plan.decision_updated_at = step.observed_at
            self._save()
            self._broadcast(
                "long_horizon_planner.unverified",
                f"[PlanStepUnverified] goal='{plan.objective[:60]}'; "
                f"operation={action_type}; progress={plan.steps_completed}/{len(plan.steps)}",
                0.58,
            )
            return

        step.attempts += 1
        step.result = result_text
        step.execution_id = execution_ref
        step.cycle_id = cycle_id
        step.output_ref = str(output_ref or "").strip()[:64]
        step.consumed_output_ref = str(consumed_output_ref or "").strip()[:64]
        step.observed_at = time.time()
        step.effect_measured = False
        episode = None
        if plan.reasoning_episode_id:
            reasoner = self._get_reasoner()
            if reasoner is not None:
                episode = reasoner.record_outcome(
                    plan.reasoning_episode_id,
                    action_type,
                    success,
                    result,
                    effect_measured=step.effect_measured,
                    execution_id=step.execution_id,
                    cycle_id=step.cycle_id,
                    output_ref=step.output_ref,
                    consumed_output_ref=step.consumed_output_ref,
                )
        revised = False
        if success:
            step.status = "completed"
            plan.steps_completed += 1
            step.execution_id = str(execution_id or "")
            step.cycle_id = cycle_id
            step.observed_at = time.time()
            step.effect_measured = False
            if plan.steps_completed >= len(plan.steps):
                plan.status = "completed"
        else:
            step.status = "failed"
            step.execution_id = str(execution_id or "")
            step.cycle_id = cycle_id
            step.observed_at = time.time()
            step.effect_measured = False
            plan.outcome_deviations.append(1.0)
            if step.attempts < 2:
                step.status = "pending"
            else:
                # Preserve completed work and move the repeatedly failing step
                # behind the remaining alternatives before trying it again.
                remaining = plan.steps[plan.steps_completed:]
                if len(remaining) > 1:
                    remaining.append(remaining.pop(0))
                    for offset, item in enumerate(remaining, plan.steps_completed):
                        item.sequence = offset
                        item.status = "pending"
                    plan.steps[plan.steps_completed:] = remaining
                plan.last_revised = time.time()
                revised = True
        next_step = self.current_step(key)
        state = "completed" if success else ("revised" if revised else "retry_pending")
        result_summary = str(result).strip()[:160] or "no result detail"
        if success and plan.status == "completed":
            current_decision = (
                f"{action_type} execution completed ({result_summary}); all planned operations "
                "are complete, but the objective effect remains unverified."
            )
        elif success:
            current_decision = (
                f"{action_type} execution completed ({result_summary}); its objective effect "
                "remains unverified. Preserve the sequence and proceed with "
                f"{next_step.operation if next_step else 'the next pending step'}."
            )
        elif revised:
            current_decision = (
                f"{action_type} failed after {step.attempts} attempts ({result_summary}). "
                f"Decision revised: defer it and proceed with "
                f"{next_step.operation if next_step else 'another available operation'}."
            )
        else:
            current_decision = (
                f"{action_type} failed once ({result_summary}). Decision: retry it once before "
                "changing the remaining sequence."
            )
        uncertainties = [
            item for item in plan.uncertainties
            if action_type not in item
        ]
        if not success:
            uncertainties.append(
                f"{action_type} was deferred after repeated failure"
                if revised else f"{action_type} has failed once and remains pending retry"
            )
        plan.current_decision = current_decision
        plan.decision_revision += 1
        plan.decision_updated_at = time.time()
        plan.last_outcome = {
            "operation": action_type,
            "success": bool(success),
            "execution_success": bool(success),
            "effect_measured": bool(step.effect_measured),
            "objective_success": bool(success) if step.effect_measured else None,
            "status": (
                "measured_outcome" if step.effect_measured
                else "execution_completed_effect_unverified" if success
                else "execution_failed_effect_unverified"
            ),
            "result": result_summary,
            "observed_at": plan.decision_updated_at,
            "execution_id": str(execution_id or "") or None,
            "cycle_id": cycle_id,
            "output_ref": step.output_ref or None,
            "consumed_output_ref": step.consumed_output_ref or None,
        }
        if episode is not None:
            plan.reasoning_confidence = episode.confidence
            plan.uncertainties = uncertainties
            reasoner.update_decision(
                plan.reasoning_episode_id,
                current_decision,
                uncertainties,
                (
                    "validated" if success else "revision_needed"
                ) if step.effect_measured else "outcome_unverified",
                execution_id=step.execution_id,
                cycle_id=step.cycle_id,
            )
        else:
            plan.uncertainties = uncertainties
        self._save()
        self._broadcast(
            "long_horizon_planner.outcome",
            f"[PlanStep] goal='{plan.objective[:60]}'; operation={action_type}; "
            f"status={state}; progress={plan.steps_completed}/{len(plan.steps)}",
            0.53 if success else 0.68,
        )
        if revised:
            self._broadcast(
                "long_horizon_planner.revision",
                f"[PlanRevised] goal='{plan.objective[:60]}'; failed={action_type}; "
                f"next={next_step.operation if next_step else 'none'}",
                0.66,
            )

    @staticmethod
    def _style_for_operation(operation: str) -> str:
        return {
            "memory_recall": "analytical",
            "self_question": "philosophical",
            "bisociative_hypothesis": "creative",
            "web_search": "technical",
            "user_question": "social",
        }.get(operation, "analytical")

    def _get_reasoner(self):
        if self._reasoner is not None:
            return self._reasoner
        try:
            from cognition.intention_reasoner import IntentionReasoner
            reasoning_path = self._path.parent / "reasoning_episodes.json"
            operation_llm = getattr(self._organism, "goal_operation_llm", None)
            if not callable(getattr(operation_llm, "generate_bare_result", None)):
                operation_llm = getattr(self._ai, "goal_operation_llm", None)
            self._reasoner = IntentionReasoner(
                self._organism,
                path=str(reasoning_path),
                operation_llm=operation_llm,
            )
        except Exception as exc:
            logger.debug("[LongHorizonPlanner] reasoner init failed: %s", exc)
            self._reasoner = False
        return self._reasoner or None

    def _broadcast(self, source: str, content: str, priority: float) -> None:
        """Publish compact plan state without bypassing workspace admission gates."""
        try:
            workspace = getattr(self._organism, "workspace", None)
            if workspace is not None and hasattr(workspace, "broadcast"):
                workspace.broadcast(
                    source=source,
                    content=content[:240],
                    priority=max(0.0, min(0.75, priority)),
                )
        except Exception as exc:
            logger.debug("[LongHorizonPlanner] workspace broadcast failed: %s", exc)

    def record_step_outcome(
        self,
        aspiration_domain: str,
        actual_cost: Optional[float] = None,
        actual_gain: Optional[float] = None,
        *,
        result: str = "",
        execution_id: str = "",
        cycle_id: Optional[int] = None,
        expected_operation: Optional[str] = None,
        expected_step_index: Optional[int] = None,
        output_ref: str = "", consumed_output_ref: str = "",
    ) -> None:
        """Serialize and bind an aspiration outcome to the step it dispatched."""
        with self._lock:
            self._record_step_outcome_locked(
                aspiration_domain,
                actual_cost=actual_cost,
                actual_gain=actual_gain,
                result=result,
                execution_id=execution_id,
                cycle_id=cycle_id,
                expected_operation=expected_operation,
                expected_step_index=expected_step_index,
                output_ref=output_ref, consumed_output_ref=consumed_output_ref,
            )

    def _record_step_outcome_locked(
        self,
        aspiration_domain: str,
        actual_cost: Optional[float] = None,
        actual_gain: Optional[float] = None,
        *,
        result: str = "",
        execution_id: str = "",
        cycle_id: Optional[int] = None,
        expected_operation: Optional[str] = None,
        expected_step_index: Optional[int] = None,
        output_ref: str = "", consumed_output_ref: str = "",
    ) -> None:
        """Complete a step only when its execution and result are attributable.

        A missing execution ID or empty result remains explicit as missing
        evidence and cannot advance progress. Results are never reconstructed
        from the plan's previous global ``last_outcome``. Measured effects are
        recorded only when both cost and gain are given. The caller must also
        bind the receipt to the operation and step index captured at dispatch.
        """
        plan = self._plans.get(aspiration_domain)
        if not plan: return
        idx = plan.steps_completed
        if idx >= len(plan.steps): return
        step = plan.steps[idx]
        observed_at = time.time()
        result_text = str(result or "").strip()[:240]
        execution_ref = str(execution_id or "").strip()
        binding_matches = (
            expected_step_index == idx
            and bool(expected_operation)
            and step.operation == expected_operation
        )
        duplicate_execution = bool(execution_ref) and any(
            item.execution_id == execution_ref for item in plan.steps
        )
        if duplicate_execution:
            logger.warning(
                "[LongHorizonPlanner] Ignored duplicate aspiration execution receipt"
            )
            return
        if not execution_ref or not result_text or not binding_matches:
            step.attempts += 1
            step.status = "unverified"
            step.result = result_text
            step.execution_id = execution_ref
            step.cycle_id = cycle_id
            step.observed_at = observed_at
            step.effect_measured = False
            step.output_ref = str(output_ref or "").strip()[:64]
            step.consumed_output_ref = str(consumed_output_ref or "").strip()[:64]
            plan.last_outcome = {
                "operation": step.operation,
                "success": None,
                "status": "unverified",
                "result": result_text,
                "result_provided": bool(result_text),
                "effect_measured": False,
                "observed_at": observed_at,
                "execution_id": execution_ref or None,
                "cycle_id": cycle_id,
                "missing_evidence": [
                    field for field, present in (
                        ("execution_id", bool(execution_ref)),
                        ("result", bool(result_text)),
                    ) if not present
                ],
            }
            if not binding_matches:
                plan.last_outcome["missing_evidence"].append("dispatched_step_binding")
            plan.current_decision = (
                f"{step.operation} was not advanced: execution receipt, non-empty result, "
                "and a matching dispatched-step binding are required; this attempt remains unverified."
            )
            plan.decision_updated_at = observed_at
            self._save()
            self._broadcast(
                "long_horizon_planner.unverified",
                f"[PlanStepUnverified] domain={aspiration_domain}; "
                f"operation={step.operation}; progress={plan.steps_completed}/{len(plan.steps)}",
                0.58,
            )
            return
        deviation = None
        if actual_cost is not None and actual_gain is not None:
            deviation = abs(actual_cost - step.expected_cost) + abs(actual_gain - step.expected_gain)
            plan.outcome_deviations.append(deviation)
        step.status = "completed"
        step.attempts += 1
        step.result = result_text
        step.execution_id = execution_ref
        step.cycle_id = cycle_id
        step.observed_at = observed_at
        step.effect_measured = deviation is not None
        step.output_ref = str(output_ref or "").strip()[:64]
        step.consumed_output_ref = str(consumed_output_ref or "").strip()[:64]
        step.pending_execution_id = ""
        step.pending_cycle_id = None
        plan.steps_completed += 1
        plan.last_outcome = {
            "operation": step.operation,
            "success": True,
            "status": "completed",
            "result": result_text,
            "result_provided": bool(result_text),
            "effect_measured": deviation is not None,
            "observed_at": observed_at,
            "execution_id": execution_ref,
            "cycle_id": cycle_id,
            "output_ref": step.output_ref or None,
            "consumed_output_ref": step.consumed_output_ref or None,
        }
        plan.decision_updated_at = observed_at
        plan.current_decision = (
            f"{step.operation} completed with recorded result."
            if result_text else
            f"{step.operation} completed, but no result detail was provided; "
            "its effect remains unmeasured."
        )
        # A terminal outcome is a completion, not a reason to replan.  The
        # previous code advanced the counter but left the plan active forever,
        # which made the UI remain at 14/15 (or show an active 15/15 plan).
        if plan.steps_completed >= len(plan.steps):
            plan.status = "completed"
            plan.current_decision = (
                f"{step.operation} completed; "
                + (f"result: {result_text}. " if result_text else
                   "no result detail was provided; effect remains unmeasured. ")
                + "the planned sequence reached its final step."
            )
            plan.decision_updated_at = observed_at
            self._broadcast(
                "long_horizon_planner.completed",
                f"[PlanCompleted] domain={aspiration_domain}; "
                f"progress={plan.steps_completed}/{len(plan.steps)}",
                0.66,
            )
        elif deviation is not None and deviation > REVISION_TRIGGER and len(plan.outcome_deviations) >= 2:
            logger.info(f"[LongHorizonPlanner] Replanning {aspiration_domain} "
                        f"(deviation={deviation:.2f})")
            threading.Thread(target=self._replan,
                             args=(aspiration_domain,), daemon=True).start()
            self._broadcast(
                "long_horizon_planner.revision",
                f"[PlanRevisionRequested] domain={aspiration_domain}; "
                f"deviation={deviation:.2f}",
                0.66,
            )
        else:
            self._broadcast(
                "long_horizon_planner.outcome",
                f"[PlanStep] domain={aspiration_domain}; operation={step.operation}; "
                + (
                    f"deviation={deviation:.2f}; progress={plan.steps_completed}/{len(plan.steps)}"
                    if deviation is not None else
                    f"effect_not_measured=true; progress={plan.steps_completed}/{len(plan.steps)}"
                ),
                0.52,
            )
        self._save()

    def record_autonomous_action_outcome(
        self,
        operation: str,
        success: bool,
        result: str = "",
        *,
        reason_code: str = "",
        aspiration_domain: Optional[str] = None,
        execution_id: str = "",
        cycle_id: Optional[int] = None,
        expected_step_index: Optional[int] = None,
        output_ref: str = "", consumed_output_ref: str = "",
    ) -> None:
        """Serialize an autonomous action outcome against its current step."""
        with self._lock:
            self._record_autonomous_action_outcome_locked(
                operation,
                success,
                result,
                reason_code=reason_code,
                aspiration_domain=aspiration_domain,
                execution_id=execution_id,
                cycle_id=cycle_id,
                expected_step_index=expected_step_index,
                output_ref=output_ref, consumed_output_ref=consumed_output_ref,
            )

    def _record_autonomous_action_outcome_locked(
        self,
        operation: str,
        success: bool,
        result: str = "",
        *,
        reason_code: str = "",
        aspiration_domain: Optional[str] = None,
        execution_id: str = "",
        cycle_id: Optional[int] = None,
        expected_step_index: Optional[int] = None,
        output_ref: str = "", consumed_output_ref: str = "",
    ) -> None:
        """Resolve the current aspiration step from a completed autonomous action.

        The caller must identify the exact aspiration plan. Inferring a plan
        from a generic operation name is ambiguous when several plans share
        the same next operation, so missing provenance fails closed.
        """
        asp = getattr(self._organism, "aspirational_self", None)
        if not asp or not aspiration_domain:
            return
        plan = self._plans.get(aspiration_domain)
        if not plan or plan.source != "aspiration" or plan.status != "active":
            return
        step = self.current_step(aspiration_domain)
        if step is None or (step.operation != operation and step.action_type != operation):
            return
        safe_reason_code = str(reason_code or "").strip().casefold()
        if not re.fullmatch(r"[a-z0-9_]{1,64}", safe_reason_code):
            safe_reason_code = "reason_unavailable" if not success else ""
        execution_ref = str(execution_id or "").strip()
        previous = plan.last_outcome if isinstance(plan.last_outcome, dict) else {}
        if execution_ref and previous.get("execution_id") == execution_ref:
            logger.warning(
                "[LongHorizonPlanner] Ignored replayed autonomous action receipt"
            )
            return
        if expected_step_index is None:
            plan.last_outcome = {
                "operation": operation,
                "success": None,
                "status": "unverified",
                "result": str(result or "")[:240],
                "result_provided": bool(str(result or "").strip()),
                "effect_measured": False,
                "execution_id": execution_ref or None,
                "cycle_id": cycle_id,
                "missing_evidence": ["dispatched_step_index"],
                "observed_at": time.time(),
            }
            if safe_reason_code:
                plan.last_outcome["reason_code"] = safe_reason_code
            plan.current_decision = (
                f"{operation} was not advanced: no step index from dispatch was "
                "provided, so the receipt cannot be bound to this plan step."
            )
            plan.decision_updated_at = plan.last_outcome["observed_at"]
            self._save()
            return
        if expected_step_index != plan.steps_completed:
            logger.warning(
                "[LongHorizonPlanner] Ignored stale aspiration receipt for step index %s",
                expected_step_index,
            )
            return
        if (
            not execution_ref
            or step.pending_execution_id != execution_ref
            or step.pending_cycle_id != cycle_id
        ):
            logger.warning(
                "[LongHorizonPlanner] Ignored autonomous outcome without its dispatch reservation"
            )
            return
        if success:
            # Only a completed operation can advance the plan. The former
            # failure path advanced it too, despite having no success evidence.
            self.record_step_outcome(
                aspiration_domain,
                result=result,
                execution_id=execution_ref,
                cycle_id=cycle_id,
                expected_operation=step.operation,
                expected_step_index=expected_step_index,
                output_ref=output_ref, consumed_output_ref=consumed_output_ref,
            )
        else:
            # A failed operation is an attempt, not completed progress.
            step.attempts += 1
            step.status = "pending"
            step.pending_execution_id = ""
            step.pending_cycle_id = None
            step.result = str(result)[:240]
            plan.last_revised = time.time()
            plan.last_outcome = {
                "operation": operation,
                "success": False,
                "status": "failed",
                "reason_code": safe_reason_code or "reason_unavailable",
                "result": str(result)[:240],
                "result_provided": bool(str(result or "").strip()),
                "effect_measured": False,
                "observed_at": plan.last_revised,
                "execution_id": execution_ref or None,
                "cycle_id": cycle_id,
            }
            plan.current_decision = (
                f"{operation} failed; aspiration step remains pending; "
                "progress was not advanced."
            )
            plan.decision_updated_at = plan.last_revised
            self._save()
            return
        # record_step_outcome() persisted step detail and plan-level receipt in
        # one save. Do not rewrite the receipt here with a second timestamp.

    def preferred_next_action(self) -> Optional[str]:
        """Action type the planner most wants to execute next."""
        asp = getattr(self._organism, 'aspirational_self', None)
        if not asp: return None
        best_tension = 0.0
        best_action  = None
        for domain, plan in self._plans.items():
            if plan.source != "aspiration":
                continue
            a = next((item for item in asp.aspirations.values()
                      if getattr(item, "domain", None) == domain), None)
            tension = getattr(a, 'tension', 0.0) if a else 0.0
            if tension > best_tension:
                step = self.current_step(domain)
                if step:
                    best_tension = tension
                    best_action  = step.action_type
        return best_action

    def status(self) -> Dict:
        active = [p for p in self._plans.values() if p.status == "active"]
        # The planner retains completed plans as history. Health/status callers
        # poll frequently and the dashboard renders only a few rows, so return
        # active plans first plus a bounded recent archive sample. Preserve the
        # complete store on disk and report its total size separately.
        ordered = sorted(
            self._plans.items(),
            key=lambda item: (
                item[1].status == "active",
                item[1].last_revised or item[1].created_at,
                item[1].created_at,
            ),
            reverse=True,
        )[:STATUS_PLAN_LIMIT]
        return {
            "active_plans": len(active),
            "total_plans": len(self._plans),
            "plans_returned": len(ordered),
            "plans": [
                {"domain": d,
                 "status": p.status,
                 "steps": len(p.steps),
                 "completed": p.steps_completed,
                 "objective": p.objective,
                 "reasoning_confidence": p.reasoning_confidence,
                 "uncertainties": p.uncertainties,
                 "next": self.current_step(d).action_type
                         if self.current_step(d) else "done"}
                for d, p in ordered
            ],
        }

    def persist_now(self) -> None:
        """Flush the latest in-memory plan before the host process exits."""
        self._save()

    def prompt_fragment(self) -> str:
        return self.prompt_fragment_for("")

    @staticmethod
    def is_plan_progress_interpretation_query(user_input: str) -> bool:
        """Recognize inference requests joining plan progress to goal attainment."""
        text = " ".join(str(user_input or "").casefold().split())
        has_plan_progress = bool(re.search(
            r"\b(?:plan|plans|planning|objective|goal|but|objectif)\w*\b.{0,100}"
            r"(?:\b\d+\s*/\s*\d+\b|\b(?:steps?|étapes?)\b)"
            r"|(?:\b\d+\s*/\s*\d+\b|\b(?:steps?|étapes?)\b).{0,100}"
            r"\b(?:plan|plans|planning|objective|goal|but|objectif)\w*\b",
            text,
        ))
        asks_for_inference = bool(re.search(
            r"\b(?:mean|imply|indicate|prove|show|signifie|signifient|"
            r"veut dire|impliqu\w*|prouve|indique|necessarily|"
            r"nécessairement|forcément|suffit(?:-il)?|suffisamment)\b", text,
        ))
        asks_about_attainment = bool(re.search(
            r"\b(?:goal|objective|but|objectif)\w*\b.{0,128}"
            r"\b(?:achieved|reached|complete|completed|attained|"
            r"atteint\w*|réalisé\w*|accompli\w*)\b"
            r"|\b(?:achieved|reached|attained|atteint\w*|réalisé\w*|"
            r"accompli\w*)\b.{0,128}\b(?:goal|objective|but|objectif)\w*\b",
            text,
        ))
        return has_plan_progress and asks_for_inference and asks_about_attainment

    @staticmethod
    def is_self_report_query(user_input: str) -> bool:
        text = " ".join(str(user_input or "").lower().split())
        if not text:
            return False
        if LongHorizonPlanner.is_goal_execution_report_query(text):
            return True
        # A question can ask what recorded execution progress *means* without
        # explicitly saying "your plan". Treat the relationship between a
        # current plan, a progress measure, and an inference about goal success
        # as a factual self-report. Do not route an explicitly user-owned plan
        # through Lumina's private planner state.
        user_owned_plan = re.search(
            r"\b(?:my|our|mon|ma|mes|notre|nos)\b.{0,48}"
            r"\b(?:plans?|goals?|objectives?|buts?|objectifs?)\b",
            text,
        )
        current_plan_reference = re.search(
            r"\b(?:active|current|recorded|displayed|visible|selected|"
            r"actif|active|actuellement|enregistr\w*|affich\w*|visible|"
            r"sélectionné|selectionne)\b.{0,36}"
            r"\b(?:plans?|goals?|objectives?|buts?|objectifs?)\b"
            r"|\b(?:plans?|goals?|objectives?|buts?|objectifs?)\b.{0,36}"
            r"\b(?:active|current|recorded|displayed|visible|selected|"
            r"actif|actuellement|enregistr\w*|affich\w*|sélectionné|selectionne)\b",
            text,
        )
        progress_measure = re.search(
            r"\b\d+\s*/\s*\d+\b"
            r"|\b(?:steps?|étapes?)\b.{0,48}\b(?:complete|completed|done|"
            r"finished|terminé\w*|achevé\w*)\b",
            text,
        )
        success_inference = LongHorizonPlanner.is_plan_progress_interpretation_query(text)
        if (
            not user_owned_plan
            and current_plan_reference
            and progress_measure
            and success_inference
        ):
            return True
        ownership_patterns = (
            r"\byour\s+(?:(?:actual|current|real|main|own|active)\s+)?goals?\b",
            r"\byour\s+(?:(?:actual|current|real|main|own|active)\s+)?plans?\b",
            # A closed-world report can be explicitly scoped to the recorded
            # planner/workspace without a possessive pronoun (for example,
            # "report the current active goal from the existing workspace
            # state"). Route that wording to the factual snapshot instead of
            # asking the LLM to improvise a self-report from generic context.
            r"\b(?:(?:current|active|dominant|existing|recorded)\s+){1,3}"
            r"(?:goals?|plans?)\b.{0,120}\b(?:workspace|planner|recorded state)\b",
            r"\b(?:workspace|planner|recorded state)\b.{0,120}"
            r"\b(?:(?:current|active|dominant|existing|recorded)\s+){1,3}"
            r"(?:goals?|plans?)\b",
            r"\b(?:ton|votre)\s+(?:(?:veritable|véritable|actuel|réel|reel|principal|propre)\s+)?(?:but|objectif|plan)s?\b",
            r"\b(?:quel(?:le)?s?\s+(?:est|sont)\s+)(?:ton|votre|tes|vos)\s+(?:but|objectif|plan)s?\b",
            # Count questions are first-person reports too, even when they use
            # the natural "how many ... do you have" form instead of "your
            # goals". Keep this as a grammatical relation (quantity + owned
            # state), rather than a list of canned question strings.
            r"\bhow\s+many\b.{0,80}\b(?:active\s+)?goals?\b.{0,60}\b(?:you|your)\b",
            r"\bcombien\b.{0,80}\b(?:objectifs?|buts?)\b.{0,60}\b(?:tu|tes|ton|vous|vos|votre)\b",
        )
        if any(re.search(pattern, text) for pattern in ownership_patterns):
            return True
        # A direct question can request a recorded self-report without a
        # possessive pronoun (notably in French: "l'objectif actuellement
        # enregistré"). Classify the grammatical relation: interrogative +
        # planner object + recorded/current next-step state. This avoids
        # requiring one canned wording or routing ordinary project questions.
        recorded_plan_report = re.search(
            r"\b(?:what|which|quel(?:le)?s?)\b.{0,100}"
            r"\b(?:goals?|plans?|planning|objectifs?|planifications?|buts?)\b"
            r".{0,160}\b(?:recorded|registered|next\s+step|current\s+step|"
            r"enregistr\w*|prochaine\s+étape|étape\s+suivante)\b",
            text,
        )
        if recorded_plan_report:
            return True
        phrases = (
            "your capability", "your capabilities", "your goal", "your goals",
            "your plan", "your planning", "your reasoning", "how do you reason",
            "how are you reasoning", "what are you planning", "what is your plan",
            "set goals", "plan for it", "your internal state", "your cognitive state",
            "factual elements", "not pure invention", "observable data",
        )
        return any(phrase in text for phrase in phrases)

    @staticmethod
    def is_goal_execution_report_query(user_input: str) -> bool:
        """Recognize a self-report joining an execution receipt to plan progress.

        Match the relationship between an owned/current audit record, its
        outcome, and a plan-step effect. Generic CI or user-task questions do
        not qualify merely because they mention results and plans.
        """
        text = " ".join(str(user_input or "").casefold().split())
        if not text:
            return False
        owned_record = bool(re.search(
            r"\b(?:your|you|current|this)\b.{0,80}\b(?:audit|cognitive|goal|plan|action|execution)\b"
            r"|\b(?:ton|ta|tes|votre|vos)\b.{0,80}\b(?:audit|cognitif|but|objectif|plan|action|exécution|execution)\b",
            text,
        ))
        outcome_relation = bool(re.search(
            r"\b(?:latest|last|recorded|persisted|recent)\b.{0,80}\b(?:outcome|result|receipt|execution)\b"
            r"|\b(?:dernier|dernière|récent|recente|enregistré|enregistrée|persisté|persistée)\b"
            r".{0,80}\b(?:résultat|resultat|issue|reçu|recu|exécution|execution|action)\b",
            text,
        ))
        plan_effect = bool(re.search(
            r"\b(?:advance|advanced|advances|complete|completed|change|update)\b.{0,80}\b(?:matching\s+)?(?:long[- ]horizon\s+)?(?:goal\s+)?(?:plan\s+)?steps?\b"
            r"|\b(?:étape|etape|plan)\b.{0,80}\b(?:avancé|avance|terminé|termine|mis à jour|mis a jour|progressé|progresse)\b",
            text,
        ))
        return owned_record and outcome_relation and plan_effect

    def should_ground_self_report(self, user_input: str) -> bool:
        text = " ".join(str(user_input or "").lower().split())
        explicit = self.is_self_report_query(text)
        short_follow_up = bool(text) and len(text.split()) <= 5
        continuing = time.time() < self._self_report_grounding_until and short_follow_up
        if explicit or continuing:
            self._self_report_grounding_until = time.time() + 300.0
            return True
        return False

    def prompt_fragment_for(
        self, user_input: str, *, allow_semantic_self_report: bool = False,
    ) -> str:
        """Return strict plan telemetry for self-reports and architecture queries.

        Aspiration steps currently have no autonomous executor route. Injecting
        their next operation into every chat turn made advisory plan state look
        like an instruction to perform or report that action, without creating
        an execution receipt. Keep it out of ordinary user conversations until
        a dispatcher can execute the step and report its outcome with evidence.
        """
        # Historical recall is a different evidence task from reporting the
        # planner's current state. Architecture wording inside a recall query
        # must not inject today's plan and let the model present it as a
        # remembered user preference or past decision.
        try:
            from cognition.memory_retrieval import is_explicit_memory_recall_query
            if is_explicit_memory_recall_query(user_input):
                return ""
        except Exception:
            logger.debug("Memory recall intent check unavailable", exc_info=True)
        if allow_semantic_self_report:
            self._self_report_grounding_until = time.time() + 300.0
            return self.factual_self_report_fragment(user_input)
        if self.should_ground_self_report(user_input):
            return self.factual_self_report_fragment(user_input)
        # Architecture and harness questions are also about Lumina's own
        # operational state, even when phrased as "the audit's objective"
        # instead of "your goal". The turn already routes these questions
        # through closed-world self-description; provide the current planner
        # facts there so the model cannot fill an evidence gap from stale chat
        # memory. This injects evidence, not a canned answer.
        try:
            from cognition.self_description import is_architecture_query
            if is_architecture_query(user_input):
                self._self_report_grounding_until = time.time() + 300.0
                return self.factual_self_report_fragment(user_input)
        except Exception:
            logger.debug("Architecture self-report telemetry unavailable", exc_info=True)
        return ""

    def factual_self_report_snapshot(self) -> Dict[str, Any]:
        """Return inspectable state facts without prompt instructions or hidden reasoning."""
        active_goals: List[Any] = []
        try:
            goal_engine = self._goal_engine()
            reporting_snapshot = getattr(
                goal_engine, "get_cached_active_goals_for_reporting", None,
            )
            if callable(reporting_snapshot):
                active_goals = reporting_snapshot(min_activation=0.10) or []
        except Exception:
            active_goals = []

        goal_topics = [
            str(getattr(goal, "topic", "")).strip()[:80]
            for goal in active_goals if str(getattr(goal, "topic", "")).strip()
        ]
        active_ids = {str(getattr(goal, "id", "")) for goal in active_goals}
        goal_plans = [
            plan for plan in self._plans.values()
            if plan.source == "goal" and plan.status == "active"
            and plan.source_id in active_ids
        ]
        # User turns can create short-lived goal plans. They must not replace
        # an autonomous aspiration in the organism's self-report or make a
        # long-running plan appear to restart at 0/4 after every chat turn.
        aspiration_plans = [
            plan for plan in self._plans.values()
            if plan.source == "aspiration" and plan.status == "active"
        ]
        plans_by_goal = {plan.source_id: plan for plan in goal_plans}
        # Prefer the active goal plan with the newest terminal execution
        # receipt. Goal activation order can change every cycle and is not
        # evidence that its plan is the one actually making progress.
        goal_plans_with_receipts = []
        for goal_plan in goal_plans:
            outcome = goal_plan.last_outcome if isinstance(goal_plan.last_outcome, dict) else {}
            observed_at = outcome.get("observed_at")
            execution_id = str(outcome.get("execution_id") or "").strip()
            try:
                observed_at = float(observed_at)
            except (TypeError, ValueError):
                observed_at = 0.0
            if execution_id and observed_at > 0:
                goal_plans_with_receipts.append((observed_at, goal_plan))
        plan = (
            max(goal_plans_with_receipts, key=lambda item: item[0])[1]
            if goal_plans_with_receipts else None
        )
        plan_selection_basis = (
            "latest_terminal_execution_receipt"
            if plan is not None else "highest_activation_without_execution_receipt"
        )
        if plan is None:
            plan = next(
                (
                    plans_by_goal[str(getattr(goal, "id", ""))]
                    for goal in active_goals
                    if str(getattr(goal, "id", "")) in plans_by_goal
                ),
                None,
            )
        if plan is None:
            plan = max(
                aspiration_plans,
                key=lambda item: item.last_revised or item.created_at,
                default=None,
            )
        if plan is None and goal_plans:
            plan = max(goal_plans, key=lambda item: item.created_at)
        if plan is not None and plan.source == "aspiration":
            plan_selection_basis = "background_aspiration_fallback"

        eligible_active_goals = [
            goal for goal in active_goals
            if str(getattr(goal, "topic", "")).strip()
        ]
        goals = [
            {
                "id": str(getattr(goal, "id", "")),
                "topic": str(getattr(goal, "topic", "")).strip()[:120],
                "origin": str(getattr(goal, "origin", "unknown")),
                "created_cycle": getattr(goal, "created_cycle", None),
                "created_at": str(getattr(goal, "created_at", "") or "")[:80],
                "source_turn_id": str(getattr(goal, "source_turn_id", "") or "")[:80] or None,
                "source_evidence_turn_ids": [
                    str(turn_id)[:80]
                    for turn_id in (getattr(goal, "source_evidence_turn_ids", []) or [])[:8]
                    if str(turn_id).strip()
                ],
                "source_evidence_turn_count": len(
                    getattr(goal, "source_evidence_turn_ids", []) or []
                ),
                "source_thought_id": str(getattr(goal, "source_thought_id", "") or "")[:80] or None,
                "source_thought_source": str(
                    getattr(goal, "source_thought_source", "") or ""
                )[:80] or None,
                "source_thought_type": str(
                    getattr(goal, "source_thought_type", "") or ""
                )[:80] or None,
                "source_concept_method": str(
                    getattr(goal, "source_concept_method", "") or ""
                )[:80] or None,
                "source_concept_kind": str(
                    getattr(goal, "source_concept_kind", "") or ""
                )[:80] or None,
                "source_concept_ref": str(
                    getattr(goal, "source_concept_ref", "") or ""
                )[:120] or None,
                "source_provenance_records": [
                    dict(record)
                    for record in (getattr(goal, "source_provenance_records", []) or [])[:8]
                    if isinstance(record, dict)
                ],
                "source_provenance_record_count": len(
                    getattr(goal, "source_provenance_records", []) or []
                ),
                "tension_source": str(getattr(goal, "tension_source", "") or "")[:80] or None,
                "tension_level": round(float(getattr(goal, "tension_level", 0.0) or 0.0), 3),
                "intent_kind": str(getattr(goal, "intent_kind", "learn")),
                "temporal_scope": str(getattr(goal, "temporal_scope", "ongoing")),
                "desired_effect": str(getattr(goal, "desired_effect", ""))[:180],
                "success_criteria": str(getattr(goal, "success_criteria", ""))[:180],
                "priority": round(float(getattr(goal, "priority", 0.0)), 3),
                "energy": round(float(getattr(goal, "energy", 0.0)), 3),
                "activation": round(
                    float(getattr(goal, "priority", 0.0))
                    * float(getattr(goal, "energy", 0.0)), 3
                ),
            }
            for goal in eligible_active_goals[:4]
        ]
        # Keep the current goal-backed plan separate from the long-running
        # aspiration below. The latter is intentionally persistent and can
        # remain unchanged across many chat turns; presenting it as the only
        # "dominant plan" made the chat trace look frozen even while the active
        # goal list changed.
        active_goal_plans_data = []
        for goal in eligible_active_goals:
            goal_id = str(getattr(goal, "id", ""))
            goal_plan = plans_by_goal.get(goal_id)
            if goal_plan is None:
                # Keep an admitted active goal visible even before the
                # planner has generated its first sequence. A missing plan is
                # meaningful state, not a reason to omit the goal from trace.
                goal_topic = str(getattr(goal, "topic", "")).strip()[:120]
                active_goal_plans_data.append({
                    "goal_topic": goal_topic,
                    "objective": str(
                        getattr(goal, "desired_effect", "") or goal_topic
                    ).strip()[:160],
                    "status": "not_planned",
                    "source": "goal",
                    "source_id": goal_id or None,
                    "steps_completed": 0,
                    "steps_total": 0,
                    "next_operation": None,
                    "next_operation_status": "not_planned",
                    "next_operation_result": None,
                    "decision_summary": (
                        "No long-horizon plan has been created for this active goal yet."
                    ),
                    "last_outcome": None,
                })
                continue
            goal_step = self.current_step(goal_plan.aspiration_domain)
            active_goal_plans_data.append({
                "goal_topic": str(getattr(goal, "topic", "")).strip()[:120],
                "objective": goal_plan.objective[:160],
                "status": goal_plan.status,
                "source": "goal",
                "source_id": goal_plan.source_id or None,
                "steps_completed": goal_plan.steps_completed,
                "steps_total": len(goal_plan.steps),
                "next_operation": goal_step.operation if goal_step else None,
                "next_operation_status": goal_step.status if goal_step else None,
                "next_operation_result": goal_step.result[:200] if goal_step else None,
                "decision_summary": (
                    goal_plan.current_decision
                    or goal_plan.decision_rationale or ""
                )[:300],
                "last_outcome": (
                    dict(goal_plan.last_outcome) if goal_plan.last_outcome else None
                ),
            })
        # Keep the singular alias during the UI/API transition; callers that
        # need a complete view should consume active_goal_plans.
        active_goal_plan_data = active_goal_plans_data[0] if active_goal_plans_data else None
        plan_data = None
        if plan is not None:
            completed = [step.operation for step in plan.steps if step.status == "completed"]
            evidenced_steps = [
                step for step in plan.steps
                if step.status == "completed"
                and bool(str(step.result or "").strip())
                and bool(str(step.execution_id or "").strip())
                and float(step.observed_at or 0.0) > 0.0
            ]
            measured_effect_steps = [
                step for step in plan.steps
                if step.status == "completed" and bool(step.effect_measured)
            ]
            next_step = self.current_step(plan.aspiration_domain)
            source_goal = None
            if plan.source == "goal":
                get_goal = getattr(self._goal_engine(), "get_goal_by_id", None)
                if callable(get_goal):
                    source_goal = get_goal(plan.source_id)
            criteria_status = (
                "verified"
                if source_goal is not None
                and getattr(source_goal, "success_criteria_verified", False) is True
                and str(getattr(source_goal, "success_criteria_evidence", "") or "").strip()
                and str(getattr(source_goal, "success_criteria_verified_by", "") or "").strip()
                else "unverified" if plan.source == "goal" else "not_applicable"
            )
            plan_data = {
                "objective": plan.objective[:160],
                "status": plan.status,
                "source": str(plan.source or "unknown"),
                "selection_basis": plan_selection_basis,
                "source_id": str(plan.source_id or "") or None,
                "next_operation_dispatch_path": (
                    "none_advisory_aspiration"
                    if plan.source == "aspiration"
                    else "goal_action_executor_candidate"
                    if plan.source == "goal"
                    else "unknown"
                ),
                "success_criteria_status": criteria_status,
                "progress_semantics": "execution_receipts_only; objective effect is tracked separately",
                "steps_completed": plan.steps_completed,
                "steps_total": len(plan.steps),
                "steps_with_execution_evidence": len(evidenced_steps),
                "steps_with_measured_effect": len(measured_effect_steps),
                "completed_steps_without_execution_evidence": max(
                    0, len(completed) - len(evidenced_steps)
                ),
                "completed_step_receipts": [
                    {
                        "operation": step.operation,
                        "execution_id": step.execution_id or None,
                        "cycle_id": step.cycle_id,
                        "observed_at": step.observed_at or None,
                        "result_recorded": bool(str(step.result or "").strip()),
                        "effect_measured": bool(step.effect_measured),
                    }
                    for step in plan.steps if step.status == "completed"
                ],
                "completed_operations": completed,
                "next_operation": next_step.operation if next_step else None,
                "next_operation_status": next_step.status if next_step else None,
                "next_operation_result": next_step.result[:200] if next_step else None,
                "reasoning_confidence": round(plan.reasoning_confidence, 3),
                "reasoning_confidence_semantics": (
                    "uncalibrated decision-support score from operation priors; not probability"
                ),
                "uncertainties": list(plan.uncertainties[:3]),
                "initial_decision": (plan.decision_rationale or "")[:240],
                "decision_summary": (
                    plan.current_decision or plan.decision_rationale or ""
                )[:500],
                "decision_revision": plan.decision_revision,
                "decision_updated_at": plan.decision_updated_at or plan.created_at,
                "last_outcome": dict(plan.last_outcome) if plan.last_outcome else None,
            }
        aspiration_data = None
        if background := max(
            aspiration_plans,
            key=lambda item: item.last_revised or item.created_at,
            default=None,
        ):
            aspiration_step = self.current_step(background.aspiration_domain)
            aspiration_data = {
                "objective": background.objective[:160],
                "status": background.status,
                "source": "aspiration",
                "steps_completed": background.steps_completed,
                "steps_total": len(background.steps),
                "completed_operations": [
                    step.operation for step in background.steps if step.status == "completed"
                ],
                "next_operation": aspiration_step.operation if aspiration_step else None,
                "next_operation_status": aspiration_step.status if aspiration_step else None,
                "reasoning_confidence": round(background.reasoning_confidence, 3),
                "decision_summary": (
                    background.current_decision or background.decision_rationale or ""
                )[:300],
                "decision_updated_at": background.decision_updated_at or background.created_at,
                "last_outcome": dict(background.last_outcome) if background.last_outcome else None,
            }
        return {
            "captured_at": time.time(),
            "active_goals": goals,
            "active_goal_count": len(eligible_active_goals),
            "active_goal_plan": active_goal_plan_data,
            "active_goal_plans": active_goal_plans_data,
            "dominant_plan": plan_data,
            "background_aspiration": aspiration_data,
        }

    def _goal_engine(self) -> Any:
        """Return the live goal engine regardless of planner construction order."""
        organism_ai = getattr(self._organism, "ai_system", None)
        return (
            getattr(organism_ai, "goal_engine", None)
            or getattr(self._ai, "goal_engine", None)
        )

    def _synchronize_goal_plans(self, persist: bool = True) -> int:
        """Close plans whose source goals are no longer active."""
        goal_engine = self._goal_engine()
        get_goal = getattr(goal_engine, "get_goal_by_id", None)
        if not callable(get_goal):
            return 0

        transitions: List[Tuple[str, str]] = []
        now = time.time()
        with self._lock:
            for key, plan in self._plans.items():
                if plan.source != "goal" or plan.status != "active":
                    continue
                goal = get_goal(plan.source_id)
                goal_status = str(
                    getattr(goal, "status", "active") if goal is not None else "abandoned"
                ).lower()
                if goal_status == "active":
                    continue
                if goal_status not in {"completed", "dormant", "abandoned", "archived"}:
                    goal_status = "inactive"
                plan.status = goal_status
                plan.last_revised = now
                plan.current_decision = (
                    f"Plan closed because its source goal is {goal_status}."
                )
                plan.decision_updated_at = now
                transitions.append((key, goal_status))

        if transitions and persist:
            self._save()
        if transitions:
            logger.info(
                "[LongHorizonPlanner] Closed %d stale goal plans: %s",
                len(transitions),
                ", ".join(f"{key}={status}" for key, status in transitions[:8]),
            )
        return len(transitions)

    def factual_self_report_fragment(self, user_input: str = "") -> str:
        snapshot = self.factual_self_report_snapshot()
        goals = snapshot["active_goals"]
        goal_count = int(snapshot.get("active_goal_count", len(goals)))
        plan = snapshot["dominant_plan"]
        goal_topics = [str(goal["topic"]) for goal in goals]
        goal_provenance = []
        for goal in goals:
            provenance = [f"origin={goal.get('origin') or 'unknown'}"]
            if goal.get("source_turn_id"):
                provenance.append(f"turn={goal['source_turn_id']}")
            if goal.get("source_thought_id"):
                provenance.append(f"thought={goal['source_thought_id']}")
            if goal.get("source_thought_source"):
                provenance.append(f"thought_source={goal['source_thought_source']}")
            if goal.get("source_concept_method"):
                provenance.append(f"concept_method={goal['source_concept_method']}")
            if goal.get("source_concept_kind"):
                provenance.append(f"concept_kind={goal['source_concept_kind']}")
            if goal.get("source_concept_ref"):
                provenance.append(f"concept_ref={goal['source_concept_ref']}")
            if goal.get("source_evidence_turn_ids"):
                provenance.append(
                    "evidence_turns=" + ",".join(goal["source_evidence_turn_ids"][:8])
                )
                if goal.get("source_evidence_turn_count", 0) > len(goal["source_evidence_turn_ids"]):
                    provenance.append(
                        f"evidence_turns_omitted={goal['source_evidence_turn_count'] - len(goal['source_evidence_turn_ids'])}"
                    )
            for source_record in goal.get("source_provenance_records", [])[:4]:
                if not isinstance(source_record, dict):
                    continue
                record_bits = [
                    f"kind={source_record.get('kind', 'unknown')}",
                    f"method={source_record.get('method', 'unknown')}",
                ]
                if source_record.get("ref"):
                    record_bits.append(f"ref={source_record['ref']}")
                record_turns = source_record.get("source_turn_ids", [])
                if isinstance(record_turns, list) and record_turns:
                    record_bits.append("turns=" + ",".join(str(item) for item in record_turns[:8]))
                provenance.append("merged_source[" + ";".join(record_bits) + "]")
            visible_source_records = min(
                4, len(goal.get("source_provenance_records", []))
            )
            if goal.get("source_provenance_record_count", 0) > visible_source_records:
                provenance.append(
                    "source_records_omitted=" + str(
                        goal["source_provenance_record_count"] - visible_source_records
                    )
                )
            if goal.get("tension_source"):
                provenance.append(
                    f"tension={goal['tension_source']}@{goal.get('tension_level', 0.0):.3f}"
                )
            if goal.get("created_cycle") is not None:
                provenance.append(f"created_cycle={goal['created_cycle']}")
            goal_provenance.append(f"{goal['topic']}: " + ", ".join(provenance))

        lines = ["[Cognitive telemetry - factual self-report]"]
        lines.append(
            f"Recorded active goal count: {goal_count}. Listed goal topics are a maximum of four: "
            + ("; ".join(goal_topics[:4]) if goal_topics else "none")
        )
        lines.append(
            "Recorded goal provenance (missing fields mean no provenance is stored): "
            + ("; ".join(goal_provenance[:4]) if goal_provenance else "none")
        )
        if not plan:
            lines.append("Operational plan: none recorded for an active goal.")
        else:
            completed = plan["completed_operations"]
            lines.append(
                f"Dominant active internal plan (it may be independent of the current "
                f"conversation): objective={plan['objective'][:100]!r}; "
                f"source={plan.get('source', 'unknown')}; "
                f"next-operation dispatch path="
                f"{plan.get('next_operation_dispatch_path', 'unknown')}; progress "
                f"{plan['steps_completed']}/{plan['steps_total']}; "
                f"{plan.get('steps_with_execution_evidence', 0)} with execution evidence, "
                f"{plan.get('completed_steps_without_execution_evidence', 0)} without; "
                f"goal criterion={plan.get('success_criteria_status', 'unknown')}; completed="
                f"{','.join(completed) if completed else 'none'}; next pending="
                f"{plan['next_operation'] or 'none'} ({plan.get('next_operation_status') or 'unknown'}); "
                "pending operation is not currently executing."
            )
            uncertainty = plan["uncertainties"][0] if plan["uncertainties"] else "none recorded"
            lines.append(
                f"Reasoning support score (uncalibrated)={plan['reasoning_confidence']:.3f}; "
                "this is an uncalibrated decision-support score, not a probability; "
                f"rationale={(plan['decision_summary'] or 'none recorded')[:180]}; "
                f"uncertainty={uncertainty[:100]}."
            )
        lines.append(
            "Persisted aspirations are desired directions, not active goals or completed plans. "
            "Conversation topics and the human's tasks are not your own goals. When describing "
            "your cognition, use only this telemetry. Answer the question directly before any "
            "reflection. Do not invent steps, "
            "exchange horizons, mode switches, progress, or priorities; label new ideas as proposals."
        )
        return "\n".join(lines)

    @staticmethod
    def is_goal_plan_query(user_input: str) -> bool:
        """Identify a direct self-report request about goals or planning."""
        text = " ".join(str(user_input or "").casefold().split())
        if LongHorizonPlanner.is_goal_execution_report_query(text):
            return True
        return bool(re.search(
            r"\b(?:goals?|plans?|planning|objectifs?|planifications?|buts?)\b",
            text,
        )) and LongHorizonPlanner.is_self_report_query(text)

    def factual_goal_plan_response(
        self,
        user_input: str,
        language: str = "auto",
        *,
        snapshot: Optional[Dict[str, Any]] = None,
        allow_semantic_progress_interpretation: bool = False,
        allow_semantic_active_plan_report: bool = False,
        allow_semantic_execution_report: bool = False,
        semantic_routing_resolved: bool = False,
    ) -> str:
        """Render goal/plan telemetry from recorded state without LLM paraphrase."""
        semantic_route_selected = bool(
            allow_semantic_active_plan_report
            or allow_semantic_execution_report
            or allow_semantic_progress_interpretation
        )
        if not semantic_route_selected:
            if semantic_routing_resolved or not self.is_goal_plan_query(user_input):
                return ""
        if snapshot is None:
            snapshot = self.factual_self_report_snapshot()
        goals = [str(item["topic"]) for item in snapshot["active_goals"] if item.get("topic")]
        goal_count = int(snapshot.get("active_goal_count", len(goals)))
        plan = snapshot.get("dominant_plan")
        if allow_semantic_execution_report:
            outcome = plan.get("last_outcome") if isinstance(plan, dict) else None
            outcome = outcome if isinstance(outcome, dict) else None
            if not outcome:
                return (
                    "Aucun reçu d’exécution GoalActionExecutor n’est enregistré dans le plan actif."
                    if str(language or "").casefold().startswith("fr") else
                    "No GoalActionExecutor execution receipt is recorded in the active plan."
                )
            execution_id = str(outcome.get("execution_id") or "").strip()
            operation = str(outcome.get("operation") or "unknown")
            success = outcome.get("success")
            receipt_matches = any(
                item.get("execution_id") == execution_id
                and item.get("operation") == operation
                and item.get("result_recorded") is True
                for item in (plan.get("completed_step_receipts") or [])
                if isinstance(item, dict)
            ) if plan else False
            advanced = success is True and bool(execution_id) and receipt_matches
            if str(language or "").casefold().startswith("fr"):
                outcome_text = (
                    "action exécutée, effet sur l’objectif non mesuré"
                    if success is True and outcome.get("effect_measured") is False else
                    "échec d’exécution, effet sur l’objectif non mesuré"
                    if success is False and outcome.get("effect_measured") is False else
                    "réussi" if success is True else
                    "échoué" if success is False else
                    str(outcome.get("status") or "non vérifié")
                )
                effect_text = (
                    "oui, le reçu correspondant confirme une étape terminée"
                    if advanced else
                    "non confirmé : aucun reçu d’étape correspondant ne prouve l’avancement"
                )
                return (
                    f"Dernier résultat enregistré dans le plan actif : {operation}, {outcome_text}; "
                    f"cycle={outcome.get('cycle_id') if outcome.get('cycle_id') is not None else 'inconnu'}; "
                    f"reçu={execution_id or 'absent'}. Avancement de l’étape : {effect_text}. "
                    f"Résultat enregistré : {str(outcome.get('result') or 'absent')[:200]}"
                )
            outcome_text = (
                "action executed; objective effect not measured"
                if success is True and outcome.get("effect_measured") is False else
                "execution failed; objective effect not measured"
                if success is False and outcome.get("effect_measured") is False else
                "succeeded" if success is True else "failed" if success is False
                else str(outcome.get("status") or "unverified")
            )
            effect_text = (
                "yes; a matching completed-step receipt confirms advancement"
                if advanced else
                "unconfirmed; no matching step receipt proves advancement"
            )
            return (
                f"Latest outcome recorded in the active plan: {operation}, {outcome_text}; "
                f"cycle={outcome.get('cycle_id') if outcome.get('cycle_id') is not None else 'unknown'}; "
                f"receipt={execution_id or 'missing'}. Plan-step advancement: {effect_text}. "
                f"Recorded result: {str(outcome.get('result') or 'missing')[:200]}"
            )
        query = " ".join(str(user_input or "").casefold().split())
        progress_claim = re.search(
            r"\b(\d+)\s*/\s*(\d+)\b"
            r"|\b(\d+)\s+(?:steps?|étapes?)\s+(?:out\s+of|sur|de)\s+(\d+)\b"
            r"|\b(\d+)\s+(?:out\s+of|of)\s+(\d+)\s+(?:steps?|étapes?)\b",
            query,
        )
        if allow_semantic_progress_interpretation and not progress_claim:
            lang = str(language or "auto").casefold().replace("_", "-")
            if not isinstance(plan, dict):
                return (
                    "Aucun plan actif enregistré ne permet d’évaluer l’atteinte de l’objectif."
                    if lang.startswith("fr") else
                    "No active recorded plan is available to assess goal attainment."
                )
            done = int(plan.get("steps_completed", 0) or 0)
            total = int(plan.get("steps_total", 0) or 0)
            measured = int(plan.get("steps_with_measured_effect", 0) or 0)
            criteria = str(plan.get("success_criteria_status") or "unknown")
            if lang.startswith("fr"):
                return (
                    f"Le nombre d’étapes enregistrées ({done}/{total}) décrit l’exécution du plan; "
                    f"il ne prouve pas à lui seul l’atteinte de l’objectif. Le snapshot indique "
                    f"{measured} étape(s) avec effet mesuré et un critère de réussite au statut "
                    f"« {criteria} »."
                )
            return (
                f"The recorded step count ({done}/{total}) describes plan execution; it does not "
                f"by itself prove goal attainment. The snapshot reports {measured} step(s) with "
                f"measured effects and a success criterion with status '{criteria}'."
            )
        if allow_semantic_progress_interpretation and progress_claim:
            numbers = next(
                (pair for pair in zip(progress_claim.groups()[::2], progress_claim.groups()[1::2])
                 if pair[0] is not None and pair[1] is not None),
                None,
            )
            if numbers is None:
                progress_claim = None
        if allow_semantic_progress_interpretation and progress_claim:
            claimed_done, claimed_total = map(int, numbers)
            current_progress = (
                f"{plan.get('steps_completed', 0)}/{plan.get('steps_total', 0)}"
                if isinstance(plan, dict) else None
            )
            lang = str(language or "auto").casefold().replace("_", "-")
            if lang.startswith("fr"):
                lines = [
                    f"Le {claimed_done}/{claimed_total} cité dans la question est un compteur d’étapes du plan, pas une mesure de l’atteinte de l’objectif. À lui seul, il décrit l’avancement enregistré; seuls les reçus attestent l’exécution des étapes, et l’effet sur l’objectif doit être mesuré séparément."
                ]
                if current_progress and current_progress != f"{claimed_done}/{claimed_total}":
                    lines.append(
                        f"Le snapshot actuel diffère : le plan enregistré est à {current_progress}. Je ne peux pas attribuer le {claimed_done}/{claimed_total} cité à cet état courant sans la trace correspondante."
                    )
                elif current_progress:
                    lines.append(
                        f"Le snapshot actuel confirme {current_progress}; le critère de réussite enregistré est « {plan.get('success_criteria_status', 'inconnu')} », ce qui ne constitue pas une preuve indépendante d’atteinte."
                    )
                else:
                    lines.append("Aucun plan actif courant ne permet de vérifier ce ratio cité.")
                return " ".join(lines)
            lines = [
                f"The {claimed_done}/{claimed_total} cited in the question is a plan-step counter, not a measure of goal attainment. By itself it describes recorded progress; only receipts attest step execution, and the effect on the goal must be measured separately."
            ]
            if current_progress and current_progress != f"{claimed_done}/{claimed_total}":
                lines.append(
                    f"The current snapshot differs: the recorded plan is at {current_progress}. I cannot attribute the cited {claimed_done}/{claimed_total} to this current state without the corresponding trace."
                )
            elif current_progress:
                lines.append(
                    f"The current snapshot confirms {current_progress}; its recorded success criterion is “{plan.get('success_criteria_status', 'unknown')}”, which is not independent evidence of attainment."
                )
            else:
                lines.append("No current active plan is available to verify the cited ratio.")
            return " ".join(lines)
        asks_for_plan = allow_semantic_active_plan_report or bool(re.search(
            r"\b(?:plan|plans|planning|planification|planifications)\b", query,
        ))
        asks_for_goals = bool(re.search(
            r"\b(?:goal|goals|objective|objectives|objectif|objectifs|but|buts)\b",
            query,
        ))
        asks_for_multiple_goals = bool(re.search(
            r"\b(?:goals|objectives|objectifs|buts)\b", query,
        ))
        show_goal_summary = not asks_for_plan or asks_for_goals
        show_plan_summary = asks_for_plan
        lang = str(language or "auto").casefold().replace("_", "-")
        if lang.startswith("fr"):
            lines = []
            if show_goal_summary and asks_for_multiple_goals:
                lines.append(
                    f"{goal_count} objectif(s) actif(s) enregistré(s) : "
                    + (" ; ".join(goals) if goals else "aucun objectif actif vérifié.")
                )
            elif show_goal_summary:
                if goals:
                    lines.append(
                        f"L’objectif actif prioritaire enregistré est « {goals[0]} » "
                        f"(activation la plus élevée parmi {goal_count} objectif(s) actif(s))."
                    )
                else:
                    lines.append("Aucun objectif actif vérifié n’est enregistré.")
            if show_plan_summary and plan:
                lines.append(
                    f"Plan interne enregistré : « {plan['objective']} » — "
                    f"{plan['steps_completed']}/{plan['steps_total']} étapes terminées; "
                    f"{plan.get('steps_with_execution_evidence', 0)} avec preuve d’exécution, "
                    f"{plan.get('completed_steps_without_execution_evidence', 0)} sans preuve; "
                    f"{plan.get('steps_with_measured_effect', 0)} avec effet de plan mesuré; "
                    f"critère de l’objectif : "
                    f"{plan.get('success_criteria_status', 'inconnu')}."
                )
                if plan.get("success_criteria_status") != "verified":
                    lines.append(
                        "Le compteur d’étapes terminées décrit l’état enregistré du plan. Seules les "
                        "étapes avec preuve attestent une exécution; ce compteur ne prouve pas que "
                        "l’objectif est atteint. Son critère de réussite n’est pas vérifié."
                    )
                if plan.get("next_operation"):
                    lines.append(
                        f"Prochaine étape enregistrée : {plan['next_operation']} "
                        f"(état : {plan.get('next_operation_status') or 'inconnu'})."
                    )
                    if plan.get("next_operation_result"):
                        lines.append(f"Détail : {plan['next_operation_result']}")
                confidence = plan.get("reasoning_confidence")
                try:
                    confidence = float(confidence)
                    confidence_recorded = math.isfinite(confidence)
                except (TypeError, ValueError, OverflowError):
                    confidence_recorded = False
                french_confidence = f"{confidence:.3f}".replace(".", ",") if confidence_recorded else None
                lines.append(
                    f"Score indicatif non calibré du planificateur (pas une probabilité) : {french_confidence}."
                    if confidence_recorded else
                    "Score indicatif du planificateur : non enregistré."
                )
                uncertainties = [
                    str(item).strip() for item in (plan.get("uncertainties") or [])
                    if str(item).strip()
                ]
                lines.append(
                    "Incertitudes enregistrées : " + "; ".join(uncertainties) + "."
                    if uncertainties else "Incertitudes enregistrées : aucune."
                )
            elif show_plan_summary:
                lines.append("Aucun plan opérationnel actif n’est enregistré.")
            lines.append("Ce compte rendu reflète l’état enregistré du système.")
        else:
            lines = []
            if show_goal_summary and asks_for_multiple_goals:
                lines.append(
                    f"{goal_count} recorded active goal(s): "
                    + ("; ".join(goals) if goals else "no verified active goal.")
                )
            elif show_goal_summary:
                if goals:
                    lines.append(
                        f"The highest-priority recorded active goal is “{goals[0]}” "
                        f"(highest activation among {goal_count} active goal(s))."
                    )
                else:
                    lines.append("No verified active goal is recorded.")
            if show_plan_summary and plan:
                lines.append(
                    f"Recorded internal plan: “{plan['objective']}” — "
                    f"{plan['steps_completed']}/{plan['steps_total']} steps complete; "
                    f"{plan.get('steps_with_execution_evidence', 0)} with execution evidence, "
                    f"{plan.get('completed_steps_without_execution_evidence', 0)} without; "
                    f"{plan.get('steps_with_measured_effect', 0)} with a measured plan effect; "
                    f"goal criterion: {plan.get('success_criteria_status', 'unknown')}."
                )
                if plan.get("success_criteria_status") != "verified":
                    lines.append(
                        "The completed-step count is the plan's recorded state. Only steps with "
                        "execution evidence attest execution; this count does not prove goal attainment. "
                        "The goal success criterion is not verified."
                    )
                if plan.get("next_operation"):
                    lines.append(
                        f"Recorded next step: {plan['next_operation']} "
                        f"(status: {plan.get('next_operation_status') or 'unknown'})."
                    )
                    if plan.get("next_operation_result"):
                        lines.append(f"Detail: {plan['next_operation_result']}")
                confidence = plan.get("reasoning_confidence")
                try:
                    confidence = float(confidence)
                    confidence_recorded = math.isfinite(confidence)
                except (TypeError, ValueError, OverflowError):
                    confidence_recorded = False
                lines.append(
                    f"Recorded planner support score (uncalibrated; not a probability): {confidence:.3f}."
                    if confidence_recorded else "Planner support score: not recorded."
                )
                uncertainties = [
                    str(item).strip() for item in (plan.get("uncertainties") or [])
                    if str(item).strip()
                ]
                lines.append(
                    "Recorded uncertainties: " + "; ".join(uncertainties) + "."
                    if uncertainties else "Recorded uncertainties: none recorded."
                )
            elif show_plan_summary:
                lines.append("No active operational plan is recorded.")
            lines.append("This report reflects the system’s recorded state.")
        return " ".join(lines)

    def _run(self) -> None:
        try:
            asp = getattr(self._organism, 'aspirational_self', None)
            if not asp: return
            top = sorted(asp.aspirations.values(),
                         key=lambda a: getattr(a,'tension',0), reverse=True)[:3]
            for aspiration in top:
                domain = aspiration.domain
                # Refresh plans created before projected-state simulation was
                # added, preserving their completed prefix and archiving only
                # the pending suffix. Also build when missing or exhausted.
                plan = self._plans.get(domain)
                stale_model = bool(
                    plan
                    and plan.source == "aspiration"
                    and plan.status == "active"
                    and plan.planning_model_version < PLANNER_MODEL_VERSION
                )
                if stale_model:
                    self._refresh_aspiration_plan_model(aspiration, plan)
                elif not plan or plan.steps_completed >= len(plan.steps):
                    new_plan = self._build_plan(aspiration)
                    if new_plan:
                        with self._lock:
                            self._plans[domain] = new_plan
            self._save()
        except Exception as e:
            logger.debug(f"[LongHorizonPlanner] _run error: {e}")

    def _replan(self, domain: str) -> None:
        asp = getattr(self._organism, 'aspirational_self', None)
        if not asp: return
        aspiration = next((item for item in asp.aspirations.values()
                           if getattr(item, "domain", None) == domain), None)
        if not aspiration: return
        new_plan = self._build_plan(aspiration)
        if new_plan:
            new_plan.last_revised = time.time()
            with self._lock:
                self._plans[domain] = new_plan
            self._save()
            self._broadcast(
                "long_horizon_planner.revision",
                f"[PlanRevised] domain={domain}; steps={len(new_plan.steps)}; "
                f"next={new_plan.steps[0].operation if new_plan.steps else 'none'}",
                0.62,
            )

    def _build_plan(self, aspiration: Any) -> Optional[Plan]:
        """Build a step sequence using WSDM costs and causal signatures."""
        loop = getattr(self._organism, '_loop', None)
        wsdm = getattr(loop, '_world_self_dynamics', None) if loop else None
        cm   = getattr(loop, '_causal_mechanism', None) if loop else None
        if not wsdm: return None

        ctx = wsdm.read_state()
        steps: List[PlanStep] = []
        energy = ctx[0]   # track projected energy through plan
        supported_operators = self._autonomous_plan_operators()

        for seq in range(min(HORIZON, 15)):
            # Select best action given projected state
            best_at, best_score, best_cost, best_gain = "analytical", 0.0, 0.05, 0.01
            best_prediction = None

            for at in ["philosophical","deep_reasoning","analytical",
                       "social","creative","technical","emotional"]:
                if self._operation_for_style(at) not in supported_operators:
                    continue
                # Get predicted costs from WSDM
                pred = wsdm.predict_from_context(at, ctx)
                if pred is None:
                    # No observations for this action in the dynamics model
                    # means no modeled consequence. Do not rank it with a
                    # fabricated cost, gain, or confidence prior.
                    continue
                try:
                    cost = abs(float(pred.self_deltas["cognitive_energy"]))
                    gain = float(pred.world_deltas["user_trust"])
                    conf = float(pred.confidence)
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
                if not all(math.isfinite(value) for value in (cost, gain, conf)):
                    continue
                if gain <= 0.0 or conf <= 0.0:
                    continue

                # Weight by causal relevance if available
                causal_mult = 1.0
                if cm:
                    sig = cm.get_signature(at)
                    if sig:
                        causal_mult = 0.5 + sig.causal_relevance.get(
                            "user_trust", 0.5
                        ) * 0.5

                score = (gain * causal_mult * conf) / max(cost, 0.01)

                # Resource reservation: skip expensive actions if energy too low
                if energy - cost < RESOURCE_FLOOR:
                    continue

                if score > best_score:
                    best_at, best_score = at, score
                    best_cost, best_gain = cost, gain
                    best_prediction = pred

            if best_score <= 0.0:
                # No modeled action fits the remaining resource budget. Do
                # not invent a recovery operator or projected energy gain.
                break
            steps.append(PlanStep(
                sequence=seq, action_type=best_at,
                expected_cost=best_cost, expected_gain=best_gain,
                operation=self._operation_for_style(best_at),
            ))
            energy = max(0.0, energy - best_cost)
            advance_context = getattr(wsdm, "advance_context", None)
            if best_prediction is not None and callable(advance_context):
                try:
                    projected = advance_context(
                        ctx,
                        best_prediction.self_deltas,
                        best_prediction.world_deltas,
                    )
                    if isinstance(projected, (list, tuple)) and len(projected) == len(ctx):
                        ctx = list(projected)
                        # The planner's reserve check uses its projected cost.
                        # Keep that state dimension aligned with the same
                        # prediction even when the dynamics implementation
                        # omits a configured delta for cognitive energy.
                        if ctx:
                            ctx[0] = min(ctx[0], energy)
                    elif ctx:
                        ctx = list(ctx)
                        ctx[0] = min(ctx[0], energy)
                except Exception as exc:
                    logger.debug(
                        "[LongHorizonPlanner] could not advance simulated context: %s",
                        type(exc).__name__,
                    )
                    if ctx:
                        ctx = list(ctx)
                        ctx[0] = min(ctx[0], energy)
            elif ctx:
                # Compatibility with older test doubles and dynamics adapters.
                # The actual WorldSelfDynamicsModel exposes advance_context.
                ctx = list(ctx)
                ctx[0] = min(ctx[0], energy)

        if not steps: return None
        return Plan(
            aspiration_domain = getattr(aspiration, 'domain', 'unknown'),
            steps             = steps,
            resource_reserve  = RESOURCE_FLOOR,
            revision_trigger  = REVISION_TRIGGER,
            horizon           = HORIZON,
            objective         = getattr(aspiration, "description", ""),
            source            = "aspiration",
            source_id         = getattr(aspiration, "domain", "unknown"),
            planning_model_version = PLANNER_MODEL_VERSION,
        )

    @staticmethod
    def _operation_for_style(style: str) -> str:
        return {
            "analytical": "memory_recall",
            "philosophical": "self_question",
            "deep_reasoning": "self_question",
            "creative": "bisociative_hypothesis",
            "technical": "web_search",
            "social": "user_question",
            "emotional": "user_question",
        }.get(style, "self_question")

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                data = {d: asdict(p) for d, p in self._plans.items()}
                data["_meta"] = {"version":"v62","persona":get_persona_name(),"ts":time.time()}
            temp = self._path.with_suffix(".tmp")
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str)
                f.flush()
            temp.replace(self._path)
        except Exception as e:
            logger.debug(f"[LongHorizonPlanner] save error: {e}")

    def _load(self) -> None:
        try:
            if not self._path.exists(): return
            data = json.loads(self._path.read_text())
            migrated_recovery_steps = False
            migrated_unverified_progress = False
            for d, p in data.items():
                if d.startswith("_"): continue
                try:
                    raw_steps = p.get("steps", [])
                    if p.get("source", "aspiration") == "aspiration":
                        for step_data in raw_steps:
                            if (step_data.get("recovery_step")
                                    and step_data.get("action_type") == "social"
                                    and step_data.get("operation") == "user_question"):
                                step_data["operation"] = "social_probe"
                                migrated_recovery_steps = True
                    steps = [PlanStep(**step_data) for step_data in raw_steps]
                    self._plans[d] = Plan(
                        aspiration_domain=p["aspiration_domain"],
                        steps=steps,
                        resource_reserve=p.get("resource_reserve",RESOURCE_FLOOR),
                        revision_trigger=p.get("revision_trigger",REVISION_TRIGGER),
                        horizon=p.get("horizon",HORIZON),
                        created_at=p.get("created_at",time.time()),
                        last_revised=p.get("last_revised",time.time()),
                        steps_completed=p.get("steps_completed",0),
                        outcome_deviations=p.get("outcome_deviations",[]),
                        objective=p.get("objective", ""),
                        source=p.get("source", "aspiration"),
                        source_id=p.get("source_id", ""),
                        success_criteria=p.get("success_criteria", "Generate and verify the planned cognitive steps"),
                        status=p.get("status", "active"),
                        reasoning_episode_id=p.get("reasoning_episode_id", ""),
                        decision_rationale=p.get("decision_rationale", ""),
                        reasoning_confidence=p.get("reasoning_confidence", 0.0),
                        uncertainties=p.get("uncertainties", []),
                        current_decision=p.get(
                            "current_decision", p.get("decision_rationale", "")
                        ),
                        decision_revision=p.get("decision_revision", 0),
                        decision_updated_at=p.get(
                            "decision_updated_at", p.get("created_at", time.time())
                        ),
                        last_outcome=p.get("last_outcome", {}),
                        unverified_legacy_claims=p.get("unverified_legacy_claims", []),
                        superseded_steps=p.get("superseded_steps", []),
                        planning_model_version=p.get("planning_model_version", 1),
                    )
                    plan = self._plans[d]
                    plan_migrated_unverified = False
                    # A worker can disappear on process shutdown after its
                    # step was reserved. Restore that exact step to pending;
                    # a dispatch receipt is not evidence of completion.
                    for index, step in enumerate(plan.steps):
                        if (
                            plan.source == "aspiration"
                            and index == plan.steps_completed
                            and step.status == "dispatched"
                            and step.pending_execution_id
                        ):
                            interrupted_id = step.pending_execution_id
                            step.pending_execution_id = ""
                            step.pending_cycle_id = None
                            step.status = "pending"
                            plan.last_outcome = {
                                "operation": step.operation,
                                "success": None,
                                "status": "interrupted",
                                "result": "Worker did not provide a terminal outcome before restart.",
                                "effect_measured": False,
                                "execution_id": interrupted_id,
                                "cycle_id": None,
                                "observed_at": time.time(),
                            }
                            plan.current_decision = (
                                f"{step.operation} was interrupted by process restart; "
                                "the step remains pending and no completion is claimed."
                            )
                            plan.decision_updated_at = plan.last_outcome["observed_at"]
                            plan_migrated_unverified = True
                    # Older versions advanced counters and wrote a plan-level
                    # success summary without a per-step execution receipt.
                    # Keep those claims for audit, but do not present or skip
                    # them as completed work.
                    first_unverified = len(plan.steps)
                    for index, step in enumerate(plan.steps):
                        if step.status != "completed":
                            first_unverified = min(first_unverified, index)
                            continue
                        has_receipt = bool(
                            str(step.result or "").strip()
                            and str(step.execution_id or "").strip()
                            and float(step.observed_at or 0.0) > 0.0
                        )
                        if not has_receipt:
                            plan.unverified_legacy_claims.append({
                                "sequence": step.sequence,
                                "operation": step.operation,
                                "result": step.result,
                                "execution_id": step.execution_id or None,
                                "cycle_id": step.cycle_id,
                                "observed_at": step.observed_at or None,
                            })
                            step.status = "unverified"
                            first_unverified = min(first_unverified, index)
                            plan_migrated_unverified = True
                            migrated_unverified_progress = True
                        elif first_unverified < index:
                            # Completed steps after an unverified gap cannot
                            # make a later prefix look contiguous.
                            plan.unverified_legacy_claims.append({
                                "sequence": step.sequence,
                                "operation": step.operation,
                                "result": step.result,
                                "execution_id": step.execution_id or None,
                                "cycle_id": step.cycle_id,
                                "observed_at": step.observed_at or None,
                            })
                            step.status = "unverified"
                            plan_migrated_unverified = True
                            migrated_unverified_progress = True
                    verified_prefix = 0
                    for step in plan.steps:
                        if step.status != "completed":
                            break
                        verified_prefix += 1
                    if plan.steps_completed != verified_prefix:
                        plan.steps_completed = verified_prefix
                        plan_migrated_unverified = True
                        migrated_unverified_progress = True
                    if plan.status == "completed" and verified_prefix < len(plan.steps):
                        plan.status = "active"
                        plan_migrated_unverified = True
                        migrated_unverified_progress = True
                    last = plan.last_outcome if isinstance(plan.last_outcome, dict) else {}
                    has_matching_last_receipt = any(
                        step.status == "completed"
                        and step.operation == str(last.get("operation") or "")
                        and str(step.execution_id or "").strip()
                        and str(step.execution_id or "").strip()
                        == str(last.get("execution_id") or "").strip()
                        and bool(str(step.result or "").strip())
                        and bool(str(last.get("result") or "").strip())
                        for step in plan.steps
                    )
                    if (
                        last.get("success") is True
                        and not has_matching_last_receipt
                    ):
                        plan.unverified_legacy_claims.append({
                            "kind": "plan_level_last_outcome",
                            **dict(last),
                        })
                        plan.last_outcome = {
                            **dict(last),
                            "success": None,
                            "status": "unverified",
                            "missing_evidence": ["execution_id", "step_receipt"],
                        }
                        plan.current_decision = (
                            "Legacy plan-level success lacked a matching step execution receipt; "
                            "progress is retained as unverified; this migration does not record "
                            "or schedule a retry."
                        )
                        plan_migrated_unverified = True
                        migrated_unverified_progress = True
                    if plan_migrated_unverified:
                        # A legacy decision string can still claim that the step
                        # succeeded even after the migration demotes that step
                        # and resets the verified prefix. Always replace it so
                        # the current trace cannot contradict the migrated state.
                        if last.get("success") is True and not has_matching_last_receipt:
                            plan.current_decision = (
                                "Legacy plan-level success lacked a matching step execution "
                                "receipt; progress remains unverified and this migration "
                                "does not schedule a retry."
                            )
                        else:
                            plan.current_decision = (
                                "Legacy completed steps without per-step execution receipts "
                                "remain unverified; this migration does not schedule a retry."
                            )
                    # Also repair plans that were already persisted as
                    # unverified by an earlier version. Their old decision text
                    # may still say "must be retried" although aspiration plans
                    # are advisory and have no dispatch path.
                    if plan.steps_completed < len(plan.steps):
                        next_step = plan.steps[plan.steps_completed]
                        if next_step.status == "unverified":
                            if plan.source == "aspiration":
                                reconciled_decision = (
                                    f"Aspiration step '{next_step.operation}' remains unverified; "
                                    "progress is unchanged and this advisory plan does not "
                                    "schedule execution."
                                )
                            else:
                                reconciled_decision = (
                                    f"Goal step '{next_step.operation}' remains unverified; "
                                    "progress is unchanged until its matching execution receipt "
                                    "and result are recorded."
                                )
                            if plan.current_decision != reconciled_decision:
                                plan.current_decision = reconciled_decision
                                plan.decision_updated_at = time.time()
                                plan_migrated_unverified = True
                                migrated_unverified_progress = True
                except Exception: pass
            if migrated_recovery_steps or migrated_unverified_progress:
                self._save()
                if migrated_recovery_steps:
                    logger.info(
                        "[LongHorizonPlanner] migrated legacy aspiration recovery steps "
                        "from user_question to social_probe"
                    )
                if migrated_unverified_progress:
                    logger.warning(
                        "[LongHorizonPlanner] demoted legacy plan progress without per-step "
                        "execution evidence; prior claims retained for audit"
                    )
        except Exception as e:
            logger.warning(f"[LongHorizonPlanner] load error: {e}")

