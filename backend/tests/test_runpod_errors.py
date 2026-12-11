"""Provider responses never escape; only confirmed capacity errors permit fallback."""

import io
import json
from urllib.error import HTTPError

import pytest

from emotion_clips.core.runpod import RunPod, RunPodError
from emotion_clips.core.settings import get_settings


@pytest.mark.parametrize(
    "detail,expected",
    [
        (
            "There are no longer any instances available with the requested specifications. Please refresh and try again.",
            True,
        ),
        ("Invalid environment: private-credential-value", False),
    ],
)
def test_classifies_capacity_without_exposing_response(monkeypatch, detail, expected):
    monkeypatch.setenv("EMOTION_CLIPS_RUNPOD_API_KEY", "test")
    get_settings.cache_clear()

    def reject(*args, **kwargs):
        raise HTTPError(
            "https://api.runpod.io/v2/pods",
            400,
            "Bad Request",
            {},
            io.BytesIO(json.dumps({"detail": detail}).encode()),
        )

    monkeypatch.setattr("urllib.request.urlopen", reject)
    with pytest.raises(RunPodError) as error:
        RunPod().create({"name": "test"})
    assert error.value.capacity is expected
    assert detail not in str(error.value)
    assert error.value.status == 400
