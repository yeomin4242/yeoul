"""A user deadline includes queueing, inference and final voice barriers.

Expiration signals cooperative cancellation; the owner still awaits the backend
so its serial worker can acknowledge cancellation and drain its response.
"""
from dataclasses import dataclass
import time


@dataclass(frozen=True)
class ASRBudget:
    created_at: float
    deadline_at: float

    @classmethod
    def start(cls, created_at=None, seconds=20):
        created_at = time.monotonic() if created_at is None else created_at
        return cls(created_at, created_at + seconds)

    def remaining(self):
        return max(0., self.deadline_at - time.monotonic())

    def expired(self):
        return time.monotonic() >= self.deadline_at
