"""Private evaluation to PublicFeedback projection interface."""

from abc import ABC, abstractmethod

from agent_memory_lab.models.evaluation import PrivateEvaluationResult
from agent_memory_lab.models.feedback import FeedbackPolicy, PublicFeedback


class FeedbackProjectionError(RuntimeError):
    """The private result could not be safely projected for a later Attempt."""


class FeedbackProjector(ABC):
    policy: FeedbackPolicy

    @abstractmethod
    def project(
        self,
        *,
        source_attempt_id: str,
        private_result: PrivateEvaluationResult,
    ) -> PublicFeedback:
        """Return the exact sealed PublicFeedback type permitted in a later Agent phase."""
