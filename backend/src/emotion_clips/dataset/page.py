"""index.html for an export package: one page to listen to every clip and read its record."""

from __future__ import annotations

import json
from html import escape
from typing import Any

CSS = (
    "body{font:17px/1.55 system-ui;max-width:1050px;margin:32px auto;padding:0 20px;color:#17263b;"
    "background:#f3f6fa}article,section{background:white;border:1px solid #ccd5e1;border-radius:14px;"
    "padding:24px;margin:20px 0}audio{display:block;width:100%;margin:8px 0 20px}pre{white-space:pre-wrap;"
    "overflow-wrap:anywhere;font-size:13px}a{color:#165aa7}blockquote{border-left:4px solid #e9b747;"
    "padding-left:14px}label{font-weight:600}.notice{background:#fff2cc;padding:16px;border-radius:10px}"
    "table{border-collapse:collapse}td,th{padding:4px 12px;text-align:left;border-bottom:1px solid #e3e8ef}"
)


def _secs(x: float) -> str:
    return f"{x:.3f}"


def _clip(rec: dict[str, Any]) -> str:
    d = rec["display_number"]
    a, q, t = rec["audio"], rec["quality"], rec["transcript"]
    review = rec["review"]
    status = {
        "draft": "Draft — not training approved.",
        "needs_correction": "Needs correction — not training approved.",
        "approved": (
            "Approved automatically — nobody listened."
            if review["reviewer"] == "auto"
            else "Approved by review."
        )
        + ("" if review["training_eligible"] else " Not yet training eligible."),
        "rejected": "Rejected: " + ", ".join(review["rejection_reasons"] or ["no reason given"]) + ".",
    }[review["status"]]
    notes = []
    if q["short_under_two_seconds"]:
        notes.append("Very short: check complete words especially carefully.")
    parts = [
        f'<article id="clip-{escape(d)}"><h2>Clip {escape(d)} · {a["duration_seconds"]:g} seconds</h2>',
        f"<p>{escape(rec['source']['file_name'])} · {rec['source']['start_seconds']:g}–"
        f"{rec['source']['end_seconds']:g} s</p>",
        f"<p><b>{escape(status)}</b> {' '.join(escape(n) for n in notes)}</p>",
    ]
    if a["archive"]:
        parts.append(
            f'<label>Original extracted audio</label><audio controls preload="metadata" '
            f'src="{escape(a["archive"]["path"])}"></audio>'
        )
    parts.append(
        f"<label>Derived {a['sample_rate_hz'] // 1000} kHz mono WAV</label>"
        f'<audio controls preload="metadata" src="{escape(a["path"])}"></audio>'
    )
    for m in rec["delivery"]["machine_suggestions"]:
        parts.append(
            f"<p>Suggested {escape(m['label'].replace('_', ' '))} within clip: "
            f"<b>{_secs(m['start_seconds'])}–{_secs(m['end_seconds'])} s</b> ({escape(m['origin'])}). "
            "Not an approved smile/laugh label.</p>"
        )
    spans = rec["delivery"]["reviewed_spans"]
    if spans:
        rows = "".join(
            f"<tr><td>{escape(sp['label'])}</td>"
            f"<td>{_secs(sp['start_seconds'])}–{_secs(sp['end_seconds'])} s</td>"
            f"<td>{escape(sp['intensity'] or '')}</td><td>{escape(sp['reviewer'] or '')}</td></tr>"
            for sp in spans
        )
        parts.append(
            "<p>Reviewed delivery:</p><table><tr><th>Label</th><th>Interval</th><th>Intensity</th>"
            f"<th>Reviewer</th></tr>{rows}</table>"
        )
    if t["verbatim_text"]:
        parts.append(
            f'<p>Reviewed verbatim text:</p><blockquote lang="hi">{escape(t["verbatim_text"])}</blockquote>'
        )
    else:
        parts.append(
            "<p>Draft ASR — correction required:</p>"
            f'<blockquote lang="hi">{escape(t["draft_text"])}</blockquote>'
        )
    parts.append(
        f"<p>Measured WAV peak {q['peak_dbfs']} dBFS; "
        f"clipped-sample fraction {q['clipped_sample_fraction']}. "
        "These do not certify sound quality.</p>"
    )
    parts.append(
        f'<p><a href="annotations/{escape(d)}.json">Annotation JSON</a> · '
        f'<a download href="{escape(a["path"])}">Download WAV</a></p>'
    )
    body = escape(json.dumps(rec, ensure_ascii=False, indent=2))
    parts.append(f"<details><summary>All fields for this clip</summary><pre>{body}</pre></details></article>")
    return "".join(parts)


def render(
    title: str, records: list[dict[str, Any]], summary: dict[str, Any], rules: str, zip_name: str | None
) -> str:
    n = len(records)
    eligible = sum(1 for r in records if r["review"]["training_eligible"])
    approved = sum(1 for r in records if r["review"]["status"] == "approved")
    links = [
        '<a href="collection-rules.txt">Collection rules</a>',
        f'<a href="manifest.jsonl">{n}-record JSONL manifest</a>',
        '<a href="field-contract.json">Field contract</a>',
    ]
    if zip_name:
        links.append(f'<a href="../{escape(zip_name)}">Download entire package</a>')
    totals = "".join(
        f"<tr><td>{escape(k.replace('_', ' '))}</td><td>{v}</td></tr>" for k, v in summary.items()
    )
    head = (
        f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" '
        f'content="width=device-width,initial-scale=1"><title>{escape(title)}</title><style>{CSS}</style>'
        f"<h1>{escape(title)}</h1><p>{n} clips · {approved} approved · {eligible} training eligible.</p>"
        '<p class="notice">Only records marked training_eligible have passed every review, rights and '
        "export gate. Draft transcripts contain errors; empty speaker IDs, rights and reviewed delivery "
        "spans mean not checked yet. Unlabelled speech is unknown, not neutral.</p>"
        f"<p>{' · '.join(links)}</p><section><h2>Totals</h2><table>{totals}</table></section>"
    )
    footer = f"<section><h2>Collection rules</h2><pre>{escape(rules)}</pre></section></html>"
    return head + "".join(_clip(r) for r in records) + footer
