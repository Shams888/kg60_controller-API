"""Reconnect retry policy: up to N tries, 1s + try-number seconds apart."""

from dataclasses import dataclass

from ..kg60.constants import RECONNECT_BASE_DELAY_S, RECONNECT_MAX_TRIES


@dataclass(frozen=True)
class ReconnectPolicy:
    max_tries: int = RECONNECT_MAX_TRIES
    base_delay_s: float = RECONNECT_BASE_DELAY_S

    def delay_after(self, attempt: int) -> float:
        """Seconds to wait after a failed attempt (1-based).

        Attempt 1 fails -> wait 1 + 1 = 2s
        Attempt 2 fails -> wait 1 + 2 = 3s
        Attempt n fails -> wait 1 + n seconds
        """

        if attempt < 1:
            raise ValueError(f"attempt must be >= 1, got {attempt}")
        return self.base_delay_s + float(attempt)
