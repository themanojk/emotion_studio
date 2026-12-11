"""Standard-library-only timed progress, also embedded in the pre-install entry point."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import Any


class Timeline:
    """Keep step timing and JSON-native counters independently of an ML library."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.steps: list[dict[str, Any]] = []
        self.details: dict[str, Any] = {}
        self.lock = threading.RLock()
        self.step_started = self.started

    def update(
        self,
        step: str,
        completed: float | None = None,
        total: float | None = None,
        unit: str = "",
        **details: Any,
    ) -> bool:
        """Return whether this update starts a new step; accept NumPy numeric counters."""
        with self.lock:
            now = time.monotonic()
            changed = not self.steps or self.steps[-1]["name"] != step
            if changed:
                self.finish("completed")
                self.step_started = now
                self.steps.append(
                    {
                        "name": step,
                        "started_at": datetime.now(UTC).isoformat(),
                        "ended_at": None,
                        "elapsed_seconds": 0.0,
                        "status": "running",
                    }
                )
            current = self.steps[-1]
            current.update(
                completed=float(completed) if completed is not None else None,
                total=float(total) if total is not None else None,
                unit=unit,
            )
            self.details.update(details)
            return changed

    def finish(self, status: str) -> None:
        """Close the current step once, preserving its measured duration."""
        with self.lock:
            if self.steps and self.steps[-1]["status"] == "running":
                self.steps[-1].update(
                    status=status,
                    ended_at=datetime.now(UTC).isoformat(),
                    elapsed_seconds=time.monotonic() - self.step_started,
                )

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-ready heartbeat and a complete timeline for this process."""
        with self.lock:
            now = time.monotonic()
            steps = [dict(item) for item in self.steps]
            current = steps[-1] if steps else {}
            if current.get("status") == "running":
                current["elapsed_seconds"] = now - self.step_started
            return {
                **self.details,
                "step": current.get("name", "Starting worker"),
                "completed": current.get("completed"),
                "total": current.get("total"),
                "unit": current.get("unit", ""),
                "elapsed_seconds": now - self.started,
                "step_elapsed_seconds": current.get("elapsed_seconds", 0.0),
                "updated_at": datetime.now(UTC).isoformat(),
                "steps": steps,
            }
