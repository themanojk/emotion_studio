#!/usr/bin/env python3
"""
What does the laughter detector hear in an audio file?

  .venv-laugh/bin/python scripts/laugh_diagnose.py "/path/to/file.mp3"

  -> also writes data/laugh-diagnose/<file>/index.html with a short clip around each moment,
     so you can listen and mark "laugh" / "not a laugh" (opens automatically on a Mac)

Prints:
  - how the file was read (length, sample rate, loudness) - near-silent audio means a decoding problem
  - the sounds the detector hears most (Speech, Music, Laughter, ...)
  - the 15 moments that sound most like laughter, with timestamps to listen to
"""
from __future__ import annotations

import html
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_laugh_dataset import SED_FPS, SED_HOP, SED_SR, SED_CHUNK_S, SoundDetector, resample  # noqa: E402
from laugh_speakers import load_audio  # noqa: E402


def hhmmss(t: float) -> str:
    t = int(t)
    return f"{t // 3600:d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    path = Path(sys.argv[1]).expanduser()
    y, sr = load_audio(path)
    dur = len(y) / sr
    rms = float(np.sqrt(np.mean(y ** 2))) if len(y) else 0.0
    peak = float(np.abs(y).max()) if len(y) else 0.0
    db = 20 * np.log10(max(rms, 1e-9))
    print(f"\nFile: {path.name}")
    print(f"  length {dur / 60:.1f} min | sample rate {sr} Hz | loudness {db:.1f} dBFS | peak {peak:.2f}")
    if rms < 0.003:
        print("  !! Audio is almost silent - it was probably not decoded properly (install ffmpeg: brew install ffmpeg)")

    det = SoundDetector("cpu")
    from panns_inference.config import labels
    y32 = resample(y, sr, SED_SR)
    step = SED_CHUNK_S * SED_SR
    parts = []
    for i in range(0, len(y32), step):
        seg = y32[i:i + step]
        n = max(1, len(seg) // SED_HOP)
        if len(seg) < SED_SR:
            seg = np.pad(seg, (0, SED_SR - len(seg)))
        parts.append(det.sed.inference(seg[None, :])[0][:n])
    fw = np.concatenate(parts)                       # (frames, 527)

    mean = fw.mean(axis=0)
    top = np.argsort(-mean)[:12]
    print("\nWhat the detector hears most (average over the file):")
    for i in top:
        print(f"  {labels[i]:<32} avg {mean[i]:.3f}   max {fw[:, i].max():.3f}")

    laugh_idx = [i for i, lb in enumerate(labels) if lb in det_laugh_labels()]
    print("\nLaughter classes over the whole file:")
    for i in laugh_idx:
        print(f"  {labels[i]:<32} max {fw[:, i].max():.3f}   seconds over 0.05: {(fw[:, i] >= 0.05).sum() / SED_FPS:.1f}")

    lp = fw[:, laugh_idx].max(axis=1)
    win = SED_FPS  # 1-second windows
    nwin = len(lp) // win
    per_sec = lp[:nwin * win].reshape(nwin, win).max(axis=1) if nwin else lp
    order = np.argsort(-per_sec)
    picked: list[int] = []
    for s in order:
        if all(abs(s - p) > 5 for p in picked):
            picked.append(int(s))
        if len(picked) == 15:
            break
    print("\nMoments that sound most like laughter (listen to these):")
    for s in sorted(picked):
        print(f"  {hhmmss(s)}   score {per_sec[s]:.3f}")
    page = write_review(path, y, sr, sorted(picked, key=lambda s: -per_sec[s]), per_sec)
    print(f"\nListen and mark them here: {page}")
    if sys.platform == "darwin":
        subprocess.run(["open", str(page)], check=False)
    print("\nMark the real laughs (Y), press \"Export marked laughs\", then cut exactly those:")
    print(f"  scripts/laugh_runner.sh folder \"{path}\" --moments ~/Downloads/{path.stem}_laughs.json -v\n")


def write_review(path: Path, y: np.ndarray, sr: int, seconds: list[int], scores: np.ndarray,
                 before: float = 4.0, after: float = 4.0) -> Path:
    import soundfile as sf
    out = Path("data/laugh-diagnose") / path.stem
    (out / "clips").mkdir(parents=True, exist_ok=True)
    cards = []
    for rank, s in enumerate(seconds, 1):
        a, b = max(0.0, s - before), min(len(y) / sr, s + 1 + after)
        name = f"{rank:02d}_{hhmmss(s).replace(':', '-')}.wav"
        sf.write(out / "clips" / name, y[int(a * sr):int(b * sr)], sr, subtype="PCM_16")
        cards.append(f"""
<div class="card" data-id="{s}">
  <div class="row"><span class="num">#{rank}</span><span class="t">{hhmmss(s)}</span>
    <span class="score">score {scores[s]:.3f}</span><span class="hint">laugh is about {before:.0f}s into the clip</span></div>
  <audio controls preload="none" src="clips/{name}"></audio>
  <div class="btns"><button class="yes">Laugh (Y)</button><button class="no">Not a laugh (N)</button></div>
</div>""")
    page = out / "index.html"
    page.write_text(f"""<!doctype html><html><head><meta charset="utf-8"><title>Laugh candidates - {html.escape(path.name)}</title>
<style>
body{{font:15px/1.5 -apple-system,system-ui,sans-serif;background:#0f1412;color:#e8efe9;max-width:820px;margin:28px auto;padding:0 16px 60px}}
h1{{font-size:20px;margin:0}} .sub{{color:#9fb3a8;margin:4px 0 16px}}
.bar{{position:sticky;top:0;background:#0f1412;padding:10px 0;border-bottom:1px solid #26332c;z-index:2}}
.card{{background:#18201c;border:2px solid #26332c;border-radius:10px;padding:12px 16px;margin:12px 0}}
.card.focus{{border-color:#5f8f75}} .card.y{{border-color:#3fbf7f}} .card.n{{border-color:#d9594c;opacity:.6}}
.row{{display:flex;gap:14px;align-items:baseline;flex-wrap:wrap}} .num{{color:#7fd6a4;font-weight:600}}
.t{{font-size:18px;font-weight:600}} .score{{background:#f2c14e;color:#1b1b1b;border-radius:4px;padding:0 6px;font-size:13px}}
.hint{{color:#9fb3a8;font-size:13px}} audio{{width:100%;margin:8px 0 4px}}
button{{background:#22302a;color:#e8efe9;border:1px solid #35463d;border-radius:6px;padding:5px 12px;cursor:pointer;font:inherit}}
.card.y .yes{{background:#2f7d55}} #export{{background:#f2c14e;color:#1b1b1b;border:0;font-weight:600;margin-left:12px}} .card.n .no{{background:#9b3a32}}
</style></head><body>
<h1>Laugh candidates: {html.escape(path.name)}</h1>
<div class="sub">Strongest {len(seconds)} moments, strongest first. Each clip runs {before:.0f}s before to {after:.0f}s after the moment.
Keys: <b>Space</b> play/pause · <b>Y</b> laugh · <b>N</b> not a laugh · <b>J/↓</b> next · <b>↑</b> previous</div>
<div class="bar"><span id="count"></span> <button id="export">Export marked laughs</button></div>
{''.join(cards)}
<script>
const KEY="laugh-diagnose:"+location.pathname; let st={{}};
try{{st=JSON.parse(localStorage.getItem(KEY)||"{{}}")}}catch(e){{}}
const cards=[...document.querySelectorAll(".card")]; let cur=0;
function paint(){{let y=0,n=0;cards.forEach(c=>{{const d=st[c.dataset.id];c.classList.toggle("y",d==="y");c.classList.toggle("n",d==="n");if(d==="y")y++;if(d==="n")n++;}});
  const lowest=cards.filter(c=>st[c.dataset.id]==="y").map(c=>parseFloat(c.querySelector(".score").textContent.split(" ")[1]));
  document.getElementById("count").textContent=`real laughs ${{y}} · not laughs ${{n}} · left ${{cards.length-y-n}}`+(lowest.length?` · lowest-scoring real laugh: ${{Math.min(...lowest).toFixed(3)}} (use a threshold just under it)`:"");}}
function save(){{try{{localStorage.setItem(KEY,JSON.stringify(st))}}catch(e){{}}paint();}}
function focus(i){{cur=Math.max(0,Math.min(cards.length-1,i));cards.forEach(c=>c.classList.remove("focus"));cards[cur].classList.add("focus");cards[cur].scrollIntoView({{block:"center",behavior:"smooth"}});}}
function mark(i,v){{st[cards[i].dataset.id]=v;save();}}
cards.forEach((c,i)=>{{c.querySelector(".yes").onclick=()=>mark(i,"y");c.querySelector(".no").onclick=()=>mark(i,"n");
  c.querySelector("audio").onplay=()=>{{cards.forEach((o,j)=>{{if(j!==i)o.querySelector("audio").pause()}});cur=i;focus(i);}};}});
document.addEventListener("keydown",e=>{{const a=cards[cur].querySelector("audio");
  if(e.key===" "){{e.preventDefault();a.paused?a.play():a.pause();}}
  else if(e.key==="y"||e.key==="Y"){{mark(cur,"y");a.pause();focus(cur+1);}}
  else if(e.key==="n"||e.key==="N"){{mark(cur,"n");a.pause();focus(cur+1);}}
  else if(e.key==="j"||e.key==="ArrowDown"){{e.preventDefault();focus(cur+1);}}
  else if(e.key==="ArrowUp"){{e.preventDefault();focus(cur-1);}}}});
function hms(t){{t=parseInt(t);return Math.floor(t/3600)+":"+String(Math.floor(t%3600/60)).padStart(2,"0")+":"+String(t%60).padStart(2,"0");}}
document.getElementById("export").onclick=()=>{{
  const laughs=cards.filter(c=>st[c.dataset.id]==="y").map(c=>+c.dataset.id).sort((a,b)=>a-b).map(hms);
  if(!laughs.length){{alert("Mark at least one laugh with Y first.");return;}}
  const blob=new Blob([JSON.stringify({{file:{json.dumps(path.name)},laughs}},null,1)],{{type:"application/json"}});
  const a=document.createElement("a");a.href=URL.createObjectURL(blob);a.download={json.dumps(path.stem + "_laughs.json")};a.click();}};
paint(); if(cards.length) focus(0);
</script></body></html>""", encoding="utf-8")
    return page


def det_laugh_labels():
    from build_laugh_dataset import LAUGH_LABELS
    return LAUGH_LABELS


if __name__ == "__main__":
    main()
