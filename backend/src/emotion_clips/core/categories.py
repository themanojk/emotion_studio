"""Category catalogue (categories.yaml): what to look for, which model classes it maps to,
how it is tagged and its default threshold."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

FAMILIES = {"event", "style"}
DETECTORS = {"panns", "ser"}


@dataclass(frozen=True)
class Category:
    name: str
    label: str
    family: str
    detector: str
    classes: tuple[str, ...]
    tag: str = ""
    span_tag: str = ""
    threshold: float = 0.1
    min_length: float = 0.1
    colour: str = "#888888"
    enabled: bool = True
    extra: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


def _parse(data: dict[str, Any]) -> dict[str, Category]:
    cats = {}
    for name, c in (data.get("categories") or {}).items():
        c = dict(c or {})
        fam, det = c.pop("family", None), c.pop("detector", None)
        if fam not in FAMILIES:
            raise ValueError(f"categories.yaml: '{name}' has family {fam!r}; use one of {sorted(FAMILIES)}")
        if det not in DETECTORS:
            raise ValueError(
                f"categories.yaml: '{name}' has detector {det!r}; use one of {sorted(DETECTORS)}"
            )
        classes = c.pop("classes", None)
        if not classes:
            raise ValueError(f"categories.yaml: '{name}' needs at least one model class")
        known = {k: c.pop(k) for k in list(c) if k in Category.__dataclass_fields__}
        cats[name] = Category(
            name=name,
            label=known.pop("label", name.title()),
            family=fam,
            detector=det,
            classes=tuple(str(x) for x in classes),
            extra=c,
            **known,
        )
    if not cats:
        raise ValueError("categories.yaml has no categories")
    return cats


@cache
def load_categories(path: str | None = None) -> dict[str, Category]:
    import yaml

    from .settings import get_settings

    p = Path(path) if path else get_settings().categories_path
    return _parse(yaml.safe_load(p.read_text(encoding="utf-8")) or {})


def get_category(name: str) -> Category:
    cats = load_categories()
    if name not in cats:
        raise KeyError(f"Unknown category '{name}'. Known: {', '.join(cats)}")
    return cats[name]


def event_categories(enabled_only: bool = True) -> list[Category]:
    return [
        c
        for c in load_categories().values()
        if c.family == "event" and c.detector == "panns" and (c.enabled or not enabled_only)
    ]
