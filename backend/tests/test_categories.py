import numpy as np
import pytest

from emotion_clips.core.categories import _parse, event_categories, get_category, load_categories
from emotion_clips.pipeline.detect import class_indices, combine


def test_shipped_catalogue_has_laugh_only_enabled():
    cats = load_categories()
    assert "laugh" in cats
    laugh = get_category("laugh")
    assert laugh.family == "event" and laugh.detector == "panns"
    assert laugh.threshold == 0.08 and laugh.min_length == 0.1
    assert [c.name for c in event_categories()] == ["laugh"]


def test_unknown_category_is_a_clear_error():
    with pytest.raises(KeyError, match="Unknown category"):
        get_category("whisper")


@pytest.mark.parametrize(
    "entry, msg",
    [
        ({"family": "mood", "detector": "panns", "classes": ["Sigh"]}, "family"),
        ({"family": "event", "detector": "magic", "classes": ["Sigh"]}, "detector"),
        ({"family": "event", "detector": "panns", "classes": []}, "at least one"),
    ],
)
def test_bad_entries_rejected(entry, msg):
    with pytest.raises(ValueError, match=msg):
        _parse({"categories": {"sigh": entry}})


def test_adding_a_category_is_config_only():
    cats = _parse(
        {
            "categories": {
                "sigh": {
                    "family": "event",
                    "detector": "panns",
                    "classes": ["Sigh"],
                    "tag": "<sigh>",
                    "threshold": 0.15,
                    "min_length": 0.2,
                }
            }
        }
    )
    assert cats["sigh"].threshold == 0.15 and cats["sigh"].tag == "<sigh>"


def test_class_indices_and_combine():
    labels = ["Speech", "Laughter", "Giggle", "Music", "Crowd", "Applause"]
    cats = _parse(
        {"categories": {"laugh": {"family": "event", "detector": "panns", "classes": ["Laughter", "Giggle"]}}}
    )
    groups = class_indices(labels, list(cats.values()))
    assert groups == {"laugh": [1, 2], "music": [3], "crowd": [4, 5]}
    fw = np.array([[0.9, 0.1, 0.3, 0.0, 0.2, 0.0], [0.1, 0.5, 0.2, 0.7, 0.0, 0.4]], dtype=np.float32)
    out = combine(fw, groups)
    assert np.allclose(out["laugh"], [0.3, 0.5]) and np.allclose(out["crowd"], [0.2, 0.4])


def test_unknown_model_class_rejected():
    cats = _parse({"categories": {"x": {"family": "event", "detector": "panns", "classes": ["Nope"]}}})
    with pytest.raises(ValueError, match="unknown AudioSet classes: Nope"):
        class_indices(["Laughter", "Music", "Crowd"], list(cats.values()))
