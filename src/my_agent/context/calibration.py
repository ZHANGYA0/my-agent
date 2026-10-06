"""Conservative, route-specific safety-margin calibration from measured model usage."""

from __future__ import annotations

from collections import defaultdict, deque


class TokenUsageCalibrator:
    def __init__(self, *, max_samples: int = 100, min_samples: int = 5) -> None:
        self._samples: dict[str, deque[int]] = defaultdict(lambda: deque(maxlen=max_samples))
        self._min_samples = min_samples

    def observe(self, route_key: str, *, estimated: int, actual: int) -> None:
        if estimated < 0 or actual <= 0:
            return
        self._samples[route_key].append(max(0, actual - estimated))

    def p99_underestimate(self, route_key: str) -> int | None:
        samples = self._samples.get(route_key)
        if samples is None or len(samples) < self._min_samples:
            return None
        ordered = sorted(samples)
        index = max(0, (99 * len(ordered) + 99) // 100 - 1)
        return ordered[index]

    def sample_count(self, route_key: str) -> int:
        return len(self._samples.get(route_key, ()))
