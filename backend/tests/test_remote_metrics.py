from emotion_clips.core import remote_metrics


def test_container_cpu_and_memory_include_child_usage(tmp_path, monkeypatch):
    now = [10.0]
    monkeypatch.setattr(remote_metrics.time, "monotonic", lambda: now[0])
    for name, value in {
        "cpu.stat": "usage_usec 1000000\nthrottled_usec 0",
        "cpu.max": "1600000 100000",
        "memory.current": "8000000",
        "memory.max": "32000000",
        "memory.stat": "inactive_file 2000000",
    }.items():
        (tmp_path / name).write_text(value)
    sampler = remote_metrics.ResourceSampler(tmp_path)
    sampler.sample("loading")
    now[0] = 12
    (tmp_path / "cpu.stat").write_text("usage_usec 9000000\nthrottled_usec 100000")
    values = sampler.sample("transcribing")
    assert values["cpu_cores_used"] == 4
    assert values["cpu_utilization_percent"] == 25
    assert values["memory_working_set_bytes"] == 6000000
    assert values["memory_peak_bytes"] == 8000000
    assert values["cpu_seconds_used"] == 8
    assert sampler.samples[-1]["step"] == "transcribing"


def test_unavailable_metrics_are_explicit(tmp_path):
    assert remote_metrics.ResourceSampler(tmp_path).sample("test") == {"metrics_source": "unavailable"}
