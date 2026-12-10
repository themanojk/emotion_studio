#!/usr/bin/env python3
"""
Listen to the laughing clips and mark each one Keep or Reject.

  python scripts/laugh_review.py                      # builds data/laugh-dataset/review.html
  open data/laugh-dataset/review.html                 # listen, press K / R, then "Export decisions"
  python scripts/laugh_review.py --apply ~/Downloads/laugh_review_decisions.json

--apply writes metadata_reviewed.jsonl and metadata_reviewed.csv with only the kept
clips (plus every neutral clip). Nothing is deleted.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
from pathlib import Path

CSV_FIELDS = ["id", "clip", "speaker", "speaker_name", "transcript", "tagged", "duration", "laugh_count",
              "laugh_types", "laugh_peak", "music", "video_id", "source_file", "source_start", "source_end", "shard"]


def load(out: Path) -> list[dict]:
    rows = []
    for line in (out / "metadata.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def build_page(out: Path, rows: list[dict]) -> Path:
    laughs = [r for r in rows if r.get("laugh_count")]
    cards = []
    for i, r in enumerate(laughs):
        flags = []
        if r.get("speaker"):
            flags.append(f"speaker {r['speaker']}" + (f" ({r['speaker_name']})" if r.get("speaker_name") else ""))
        if r.get("laugh_types"):
            flags.append(r["laugh_types"].replace("speech_laugh", "laughing while talking"))
        if r.get("owner_ambiguous"):
            flags.append("who laughed? unsure")
        if "caption+audio" in (r.get("laugh_source") or []):
            flags.append("caption-marked")
        if r.get("audience_hint"):
            flags.append("audience?")
        if r.get("hindi_prob") is not None:
            flags.append(f"hindi {r['hindi_prob']:.2f}")
        flags.append(f"laugh {r.get('laugh_peak', 0):.2f}")
        tagged = html.escape(r["tagged"]).replace("&lt;laugh&gt;", '<span class="tag">&lt;laugh&gt;</span>')
        if r.get("video_id"):
            src = (f'<a href="https://www.youtube.com/watch?v={html.escape(r["video_id"])}'
                   f'&t={int(r.get("video_start", 0))}s" target="_blank">YouTube</a>')
        else:
            src = html.escape(f"{r.get('source_file', '')} @ {r.get('source_start', 0):.1f}s")
        cards.append(f"""
<div class="card" data-id="{html.escape(r['id'])}" data-i="{i}">
  <div class="row"><span class="num">{i + 1}</span>
    <span class="meta">{html.escape(r['id'])} · {r['duration']:.1f}s · {' · '.join(html.escape(f) for f in flags)}
    · {src}</span></div>
  <audio controls preload="none" src="{html.escape(r['clip'])}"></audio>
  <p lang="hi">{tagged}</p>
  <div class="btns"><button class="keep">Keep (K)</button><button class="rej">Reject (R)</button>
    <select class="why"><option value="">reason…</option><option>audience laughing</option>
    <option>not Hindi</option><option>wrong transcript</option><option>tag in wrong place</option>
    <option>no laugh</option><option>wrong speaker</option><option>noisy / music</option></select></div>
</div>""")
    page = f"""<!doctype html><html><head><meta charset="utf-8"><title>Laugh clip review</title>
<style>
body{{font:15px/1.5 -apple-system,system-ui,sans-serif;background:#0f1412;color:#e8efe9;max-width:900px;margin:28px auto;padding:0 16px 80px}}
h1{{font-size:20px;margin:0}} .sub{{color:#9fb3a8;margin:4px 0 18px}}
.bar{{position:sticky;top:0;background:#0f1412;padding:10px 0;border-bottom:1px solid #26332c;display:flex;gap:14px;align-items:center;z-index:2}}
.card{{background:#18201c;border:2px solid #26332c;border-radius:10px;padding:12px 16px;margin:12px 0}}
.card.focus{{border-color:#5f8f75}} .card.k{{border-color:#3fbf7f}} .card.r{{border-color:#d9594c;opacity:.65}}
.meta{{color:#9fb3a8;font-size:13px}} .num{{display:inline-block;min-width:28px;color:#7fd6a4;font-weight:600}}
a{{color:#7fd6a4}} audio{{width:100%;margin:8px 0 4px}} p{{margin:4px 0 8px;font-size:18px}}
.tag{{background:#f2c14e;color:#1b1b1b;border-radius:4px;padding:0 4px;font-size:13px;font-weight:600}}
button,select{{background:#22302a;color:#e8efe9;border:1px solid #35463d;border-radius:6px;padding:5px 12px;cursor:pointer;font:inherit}}
.card.k .keep{{background:#2f7d55}} .card.r .rej{{background:#9b3a32}}
#export{{background:#f2c14e;color:#1b1b1b;border:0;font-weight:600}}
</style></head><body>
<h1>Laughing clips — review</h1>
<div class="sub">{len(laughs)} clips. Keep only clips where the <b>speaker</b> laughs while talking and the Hindi text matches.
Keys: <b>Space</b> play/pause · <b>K</b> keep · <b>R</b> reject · <b>J/↓</b> next · <b>↑</b> previous. Decisions are saved in this browser.</div>
<div class="bar"><span id="count"></span><button id="export">Export decisions</button></div>
{''.join(cards)}
<script>
const KEY = "laugh-review:" + location.pathname;
let st = {{}};
try {{ st = JSON.parse(localStorage.getItem(KEY) || "{{}}"); }} catch (e) {{}}
const cards = [...document.querySelectorAll(".card")];
let cur = 0;
function save() {{ try {{ localStorage.setItem(KEY, JSON.stringify(st)); }} catch (e) {{}} paint(); }}
function paint() {{
  let k = 0, r = 0;
  cards.forEach(c => {{
    const d = st[c.dataset.id] || {{}};
    c.classList.toggle("k", d.decision === "keep"); c.classList.toggle("r", d.decision === "reject");
    c.querySelector(".why").value = d.reason || "";
    if (d.decision === "keep") k++; if (d.decision === "reject") r++;
  }});
  document.getElementById("count").textContent = `kept ${{k}} · rejected ${{r}} · left ${{cards.length - k - r}}`;
}}
function focus(i) {{
  cur = Math.max(0, Math.min(cards.length - 1, i));
  cards.forEach(c => c.classList.remove("focus"));
  cards[cur].classList.add("focus"); cards[cur].scrollIntoView({{block: "center", behavior: "smooth"}});
}}
function decide(i, decision) {{
  const id = cards[i].dataset.id; st[id] = Object.assign(st[id] || {{}}, {{decision}}); save();
}}
cards.forEach((c, i) => {{
  c.querySelector(".keep").onclick = () => {{ decide(i, "keep"); }};
  c.querySelector(".rej").onclick = () => {{ decide(i, "reject"); }};
  c.querySelector(".why").onchange = e => {{ const id = c.dataset.id;
    st[id] = Object.assign(st[id] || {{}}, {{reason: e.target.value}}); save(); }};
  c.querySelector("audio").onplay = () => {{ cards.forEach((o, j) => {{ if (j !== i) o.querySelector("audio").pause(); }}); cur = i; focus(i); }};
}});
document.addEventListener("keydown", e => {{
  if (e.target.tagName === "SELECT") return;
  const a = cards[cur].querySelector("audio");
  if (e.key === " ") {{ e.preventDefault(); a.paused ? a.play() : a.pause(); }}
  else if (e.key === "k" || e.key === "K") {{ decide(cur, "keep"); a.pause(); focus(cur + 1); }}
  else if (e.key === "r" || e.key === "R") {{ decide(cur, "reject"); a.pause(); focus(cur + 1); }}
  else if (e.key === "j" || e.key === "ArrowDown") {{ e.preventDefault(); focus(cur + 1); }}
  else if (e.key === "ArrowUp") {{ e.preventDefault(); focus(cur - 1); }}
}});
document.getElementById("export").onclick = () => {{
  const blob = new Blob([JSON.stringify(st, null, 1)], {{type: "application/json"}});
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
  a.download = "laugh_review_decisions.json"; a.click();
}};
paint(); if (cards.length) focus(0);
</script></body></html>"""
    path = out / "review.html"
    path.write_text(page, encoding="utf-8")
    return path


def apply(out: Path, rows: list[dict], decisions_path: Path) -> None:
    decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
    kept, rejected, undecided = [], 0, 0
    for r in rows:
        if not r.get("laugh_count"):
            kept.append(r)                      # neutral clips are kept as they are
            continue
        d = (decisions.get(r["id"]) or {}).get("decision")
        if d == "keep":
            kept.append(r)
        elif d == "reject":
            rejected += 1
        else:
            undecided += 1
    (out / "metadata_reviewed.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept), encoding="utf-8")
    with open(out / "metadata_reviewed.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, delimiter="|", extrasaction="ignore")
        w.writeheader()
        w.writerows(kept)
    (out / "review_decisions.json").write_text(json.dumps(decisions, ensure_ascii=False, indent=1), encoding="utf-8")
    laugh_kept = sum(1 for r in kept if r.get("laugh_count"))
    print(f"Kept {laugh_kept} laughing clips (+{len(kept) - laugh_kept} neutral), rejected {rejected}, "
          f"undecided {undecided} (left out).")
    print(f"Wrote {out / 'metadata_reviewed.jsonl'} and metadata_reviewed.csv")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="data/laugh-dataset")
    p.add_argument("--apply", help="Path to the exported laugh_review_decisions.json")
    args = p.parse_args()
    out = Path(args.out)
    rows = load(out)
    if args.apply:
        apply(out, rows, Path(args.apply).expanduser())
    else:
        page = build_page(out, rows)
        print(f"Review page: {page}  ({sum(1 for r in rows if r.get('laugh_count'))} laughing clips)")


if __name__ == "__main__":
    main()
