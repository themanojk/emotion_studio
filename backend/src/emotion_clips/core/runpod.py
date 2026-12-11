"""Small RunPod REST v2 adapter; creation is deliberately never retried blindly."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlencode

from .settings import get_settings


class RunPodError(RuntimeError):
    """A sanitized provider error: responses may contain secret environment values."""

    def __init__(self, message: str, status: int | None = None, *, capacity: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.capacity = capacity


class RunPod:
    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        settings = get_settings()
        if not settings.runpod_api_key:
            raise RunPodError("RunPod API key is not configured")
        if settings.runpod_api_url != "https://api.runpod.io/v2":
            raise RunPodError("RunPod API URL must be the official HTTPS v2 endpoint")
        request = urllib.request.Request(
            settings.runpod_api_url + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Authorization": f"Bearer {settings.runpod_api_key.get_secret_value()}",
                "Content-Type": "application/json",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                payload = response.read()
                return json.loads(payload) if payload else None
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and method in {"GET", "DELETE"}:
                return None
            # Classify a known definitive placement rejection without retaining response text,
            # which may echo secret environment values. Other failures never trigger fallback.
            capacity = False
            if exc.code == 400 and method == "POST" and path == "/pods":
                try:
                    error = json.loads(exc.read(65536))
                    capacity = isinstance(error, dict) and error.get("detail") in {
                        "There are no longer any instances available with the requested "
                        "specifications. Please refresh and try again.",
                        "There are no longer any instances available.",
                    }
                except (ValueError, OSError):
                    pass
            raise RunPodError(
                f"RunPod {method} failed with HTTP {exc.code}", exc.code, capacity=capacity
            ) from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            raise RunPodError("RunPod response unavailable; reconcile before retrying creation") from None

    def find(self, name: str) -> dict[str, Any] | None:
        cursor = None
        matches: list[dict[str, Any]] = []
        while True:
            query = "?" + urlencode({"cursor": cursor}) if cursor else ""
            result = self.request("GET", "/pods" + query)
            matches.extend(p for p in result["pods"] if p["name"] == name)
            page = result.get("pagination", {})
            cursor = page.get("nextCursor")
            if not page.get("hasNextPage") or not cursor:
                break
        if len(matches) > 1:
            raise RunPodError("Multiple pods match this job; manual reconciliation required")
        return matches[0] if matches else None

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = self.request("POST", "/pods", payload)
        if not result or not result.get("id"):
            raise RunPodError("Pod creation outcome unknown; reconcile before retrying")
        return result

    def get(self, pod_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", pod_id):
            raise RunPodError("Invalid pod identifier")
        result: dict[str, Any] | None = self.request("GET", f"/pods/{pod_id}")
        return result

    def terminate(self, pod_id: str, expected_name: str) -> None:
        pod = self.get(pod_id)
        if pod is None:
            return
        if pod.get("name") != expected_name or pod.get("cluster"):
            raise RunPodError("Refusing to terminate a pod not owned by this job")
        self.request("DELETE", f"/pods/{pod_id}")
