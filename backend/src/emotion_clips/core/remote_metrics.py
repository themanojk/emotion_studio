"""Container-wide cgroup measurements, including child transcription workers."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any


class ResourceSampler:
    """Measure allocated CPU usage and memory without confusing host RAM with pod limits."""

    def __init__(self, root: Path = Path("/sys/fs/cgroup")) -> None:
        self.root = root
        self.samples: list[dict[str, Any]] = []
        self.previous: tuple[float, float] | None = None
        self.initial: tuple[float, float] | None = None
        self.peak_memory = 0
        self.peak_working_set = 0
        self.peak_cores = 0.0

    def sample(self, step: str) -> dict[str, Any]:
        """Missing cgroup v2 counters remain unavailable, rather than invented zero usage."""
        try:
            now = time.monotonic()
            stats = dict(line.split() for line in (self.root / "cpu.stat").read_text().splitlines())
            usage = int(stats["usage_usec"]) / 1_000_000
            quota, period = (self.root / "cpu.max").read_text().split()
            capacity = int(quota) / int(period) if quota != "max" else None
            if capacity is None:
                cpus = (self.root / "cpuset.cpus.effective").read_text().strip().split(",")
                capacity = float(
                    sum(int(part.split("-")[-1]) - int(part.split("-")[0]) + 1 for part in cpus if part)
                )
            memory = int((self.root / "memory.current").read_text())
            limit_text = (self.root / "memory.max").read_text().strip()
            limit = int(limit_text) if limit_text != "max" else None
            memory_stats = dict(line.split() for line in (self.root / "memory.stat").read_text().splitlines())
            working_set = max(0, memory - int(memory_stats.get("inactive_file", 0)))
            if self.initial is None:
                self.initial = now, usage
            cores = (usage - self.previous[1]) / max(now - self.previous[0], 0.001) if self.previous else 0.0
            self.previous = now, usage
            self.peak_memory = max(self.peak_memory, memory)
            self.peak_working_set = max(self.peak_working_set, working_set)
            self.peak_cores = max(self.peak_cores, cores)
            cpu_seconds = max(0, usage - self.initial[1])
            result: dict[str, Any] = {
                "cpu_cores_used": round(max(0, cores), 3),
                "cpu_capacity_cores": capacity,
                "cpu_utilization_percent": round(100 * cores / capacity, 2) if capacity else None,
                "cpu_peak_cores_used": round(self.peak_cores, 3),
                "cpu_seconds_used": round(cpu_seconds, 3),
                "cpu_average_cores_used": round(cpu_seconds / max(now - self.initial[0], 0.001), 3),
                "memory_bytes": memory,
                "memory_limit_bytes": limit,
                "memory_peak_bytes": self.peak_memory,
                "memory_working_set_bytes": working_set,
                "memory_peak_working_set_bytes": self.peak_working_set,
                "cpu_throttled_seconds": int(stats.get("throttled_usec", 0)) / 1_000_000,
                "metrics_source": "cgroup_v2",
            }
            if len(self.samples) < 4000:
                self.samples.append({"elapsed_seconds": now - self.initial[0], "step": step, **result})
            return result
        except (OSError, ValueError, KeyError):
            return {"metrics_source": "unavailable"}
