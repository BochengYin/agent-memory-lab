"""Opt-in bounded goal controller for the separately versioned Pandas diagnostic.

An outer turn is one native CLI invocation in the same provider session, not
one model request. Only completed, frozen candidates enter the evaluator cache.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import json
import math
import time

from agent_memory_lab.experiment_orchestrator.memory_probe_application import ProbeExecution
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession
from agent_memory_lab.interfaces.transport import AgentProcessTransport


class PandasGoalControl:
    MAX_TURNS = 6
    MAX_SECONDS = 3600
    MAX_REQUESTS = 120
    # 180 evaluation + 30 diagnostic close + 30 evaluation stop + 120 position
    # close + 30 emergency cleanup + 90 observation/persistence margin. These
    # are within, not added to, the work cap; runtime reports actual compliance.
    RESERVE_SECONDS = 480

    def __init__(self, recorder, *, clock=time.monotonic, observe=None,
                 max_turns=6, max_seconds=3600, max_requests=120, resource_observer=None, memory_probe=False):
        if (type(max_turns) is not int or not 1 <= max_turns <= 6
                or type(max_seconds) is not int or not 481 <= max_seconds <= 3600
                or type(max_requests) is not int or not 1 <= max_requests <= 300):
            raise ValueError("goal limits must fit the authorized six-turn/hour/300-request ceiling")
        self.memory_probe = memory_probe
        self.MAX_TURNS, self.MAX_SECONDS, self.MAX_REQUESTS = max_turns, max_seconds, max_requests
        if observe is None:
            from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import observe_goal_budget
            observe = observe_goal_budget
        self.recorder, self.clock, self.observer = recorder, clock, observe
        self.started = None
        self.turn = 0
        self.turns = []
        self.cache = {}
        self.budget = {}
        self.last_observed_budget = None
        self.stop_reason = None
        self.last_verified = None
        self.last_reused = False
        self.resource_observer = resource_observer
        self.resources = None
        self.resource_failure = False
        self.resource_stop_reason = None
        self.position = None

    def start(self, secret_filter):
        if self.started is not None:
            raise ValueError("a goal controller cannot be reused across runs")
        self.started = self.clock()
        self.recorder.bind_secret_filter(secret_filter)

    def observe(self, position, *, required=True):
        self.budget = self.observer(position)
        if self.budget.get("status") != "observed":
            if required:
                raise ValueError("goal cumulative budget evidence unavailable")
        else:
            self.last_observed_budget = dict(self.budget)
        return self.budget

    def sample_active_resources(self, *, before):
        # Solver containers are paused outside an agent lease. This hook runs
        # inside run_agent_phase, never from phase_result/begin_turn.
        if self.resource_observer is None:
            return
        observed = self.resource_observer(self.position)
        from agent_memory_lab.experiment_orchestrator.pandas_goal_resources import resource_incident
        if observed.get("status") != "observed":
            self.resource_stop_reason = "solver_resource_evidence_unproven"
            self.resource_failure = True
            if before:
                raise ValueError("goal solver resource evidence unavailable")
        elif self.resources is not None:
            reasons = resource_incident(self.resources, observed)
            if reasons:
                self.resource_failure = True
                self.resource_stop_reason = ("solver_resource_evidence_unproven"
                    if "resource_evidence_unproven" in reasons else "solver_resource_exhaustion")
        self.resources = observed
        if self.turns:
            self.turns[-1]["resources_before" if before else "resources_after"] = observed

    def _budget_reason(self):
        if self.budget.get("request_limit_reached") is True:
            return "model_request_limit"
        if self.budget.get("wall_time_limit_reached") is True:
            return "model_wall_limit"
        if self.clock() - self.started >= self.MAX_SECONDS - self.RESERVE_SECONDS:
            return "total_wall_reservation"
        return None

    def begin_turn(self, number, position, configured_seconds):
        self.position = position
        self.observe(position)
        reason = self._budget_reason()
        if number > self.MAX_TURNS:
            reason = "outer_turn_limit"
        if reason:
            self.stop_reason = reason
            return None
        if number != self.turn + 1:
            raise ValueError("goal turns must be consecutive")
        remaining = self.MAX_SECONDS - (self.clock() - self.started) - self.RESERVE_SECONDS
        ceiling = min(configured_seconds, math.floor(remaining))
        if ceiling < 2:
            self.stop_reason = "total_wall_reservation"
            return None
        self.turn = number
        self.turns.append({"turn": number, "supervisor_timeout_seconds": ceiling,
                           "budget_at_start": dict(self.budget)})
        self.recorder.begin_turn(number)
        return ceiling

    def budget_outcome(self, previous):
        # Previous verified snapshots remain in last_verified; a budget stop is
        # not a newly evaluated patch and must not claim its own test outcomes.
        return ProbeExecution("budget_exhausted", failure_reason=self.stop_reason)

    def evaluation_timeout(self, configured_seconds):
        # Recheck after diagnostic sealing/observations rather than assuming
        # all synchronous overhead fitted the pre-turn reservation.
        remaining = math.floor(self.MAX_SECONDS - (self.clock() - self.started) - 180)
        if remaining < 2:
            self.stop_reason = "total_wall_reservation"
            return None
        return min(configured_seconds, remaining)

    def diagnostic_stopped(self, outcome):
        if self.resource_failure:
            self.stop_reason = self.resource_stop_reason
            return ProbeExecution("infrastructure_failed", failure_reason=self.stop_reason)
        if self.budget.get("status") != "observed":
            self.stop_reason = "goal_budget_unproven"
            return ProbeExecution("infrastructure_failed", failure_reason=self.stop_reason)
        reason = self._budget_reason()
        if reason:
            self.stop_reason = reason
            return self.budget_outcome(outcome)
        self.stop_reason = outcome.failure_reason
        return outcome

    @staticmethod
    def cache_key(candidate):
        return (candidate.evaluator_snapshot_tree_sha256,
                json.dumps(asdict(candidate.semantic_commitment), sort_keys=True))

    def cached_evaluation(self, candidate):
        found = self.cache.get(self.cache_key(candidate))
        self.last_reused = found is not None
        return found

    def remember_evaluation(self, candidate, evaluation):
        if evaluation.infrastructure_failure:
            return
        if evaluation.evaluator_snapshot_tree_sha256 != candidate.evaluator_snapshot_tree_sha256:
            raise ValueError("goal evaluation does not match the frozen candidate")
        self.cache[self.cache_key(candidate)] = evaluation

    def evaluated(self, number, outcome, evidence):
        self.last_verified = {"turn": number, **evidence}
        self.turns[-1]["verification"] = self.last_verified
        if outcome.target_pass and outcome.regression_pass:
            self.stop_reason = "goal_satisfied"

    def prompt(self, number):
        reused = ("The preceding snapshot was unchanged; its prior verification was reused. "
                  "A repeated conclusion is not new evidence. " if self.last_reused else "")
        return (
            "\n\nPersistent task goal: implement the entire public task specification and preserve "
            "existing behavior. Completion requires BOTH target verification and the separately "
            "qualified initially-passing regression checks to pass. The harness, not your final "
            "message, decides completion. A known failing baseline guard is tracked separately.\n"
            f"This is outer turn {number} of at most {self.MAX_TURNS}, including the initial turn, "
            f"in the same session. Across all turns this run has at most {self.MAX_REQUESTS} model requests and "
            f"{self.MAX_SECONDS} seconds including verification and cleanup. Submit your best candidate before the diagnostic time expires. "
            "Work locally, offline, at the configured effort. " + reused +
            "Use available public code, examples and tests to identify unfinished behavior. "
            "After a failed verification, form a concrete local reproducer, implement a correction, "
            "and run focused visible tests before submitting again. Do not merely repeat the prior "
            "answer. Do not fetch upstream solutions or access private harness/evaluator assets. "
            "In your final message report the changed behavior, public tests run and remaining gaps."
        )

    def wrap_agent(self, delegate):
        from agent_memory_lab.experiment_orchestrator.pandas_goal_trace import GoalTraceAgent
        return GoalTraceAgent(_GoalAgent(delegate, self), self.recorder)

    def metadata(self):
        return {"schema": "pandas-goal-control/v1", "max_outer_turns": self.MAX_TURNS,
                "max_total_seconds": self.MAX_SECONDS, "max_model_requests": self.MAX_REQUESTS,
                "elapsed_seconds": self.clock() - self.started,
                "remaining_cleanup_and_evaluation_reserve_seconds": self.RESERVE_SECONDS,
                "turns": self.turns, "budget": self.budget, "stop_reason": self.stop_reason,
                "last_observed_budget": self.last_observed_budget,
                "unique_evaluations": len(self.cache), "last_verified": self.last_verified,
                "resources": self.resources, "resource_failure": self.resource_failure,
                "resource_stop_reason": self.resource_stop_reason,
                "public_tool_trace": self.recorder.metadata()}

    def finish(self, outcome):
        if self.stop_reason is None:
            self.stop_reason = ("outer_turn_limit" if outcome.status == "completed"
                                and self.turn == self.MAX_TURNS else outcome.failure_reason
                                or "run_finished")
        result = self.metadata()
        result["total_wall_limit_respected"] = result["elapsed_seconds"] <= self.MAX_SECONDS
        return result


class _GoalAgent(CodingAgent):
    def __init__(self, delegate, controller):
        self.delegate, self.controller = delegate, controller

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        prompt = request.initial_input + self.controller.prompt(1)
        session = self.delegate.start_coding_task_session(replace(request, initial_input=prompt))
        return _GoalSession(session, self.controller, request.initial_input, prompt)


class _GoalSession(CodingTaskSession):
    def __init__(self, delegate, controller, original, first_prompt):
        self.delegate, self.controller = delegate, controller
        self.original, self.first_prompt = original, first_prompt
        self.first = True

    @property
    def agent_session_id(self):
        return self.delegate.agent_session_id

    def run_agent_phase(self, request, transport):
        if self.first:
            if request.input_text != self.original:
                raise ValueError("goal first request changed task")
            text = self.first_prompt
            self.first = False
        else:
            text = request.input_text + self.controller.prompt(self.controller.turn)
        self.controller.sample_active_resources(before=True)
        try:
            return self.delegate.run_agent_phase(replace(request, input_text=text),
                                                 _GoalBudgetTransport(transport, self.controller))
        finally:
            self.controller.sample_active_resources(before=False)

    def finalize(self, request, transport):
        return self.delegate.finalize(request, transport)


class _GoalBudgetTransport(AgentProcessTransport):
    """Expose the authoritative cumulative cap to the native CLI result parser.

    A terminal failed turn caused by this cap can still freeze the current patch,
    using the adapter's existing bounded-phase parser path. No stdout is changed.
    """
    def __init__(self, delegate, controller):
        self.delegate, self.controller = delegate, controller
        self.cumulative_limit_reached = False

    @property
    def model_request_limit_exhausted(self):
        return self.cumulative_limit_reached or self.delegate.model_request_limit_exhausted

    def execute_agent_process(self, request):
        result = self.delegate.execute_agent_process(request)
        observation = self.controller.observe(self.controller.position)
        self.cumulative_limit_reached = observation.get("request_limit_reached") is True
        return result

    def __getattr__(self, name):
        return getattr(self.delegate, name)
