import type { AudioMapData } from "@/api/hooks";

export type CleanupNote = { key: string; level: "warn" | "info"; text: string };

const share = (v: number) => `${(v * 100).toFixed(v < 0.1 ? 1 : 0)}%`;

/** What the audio map's numbers mean for cleaning the recording up, in words. */
export function cleanupNotes(s: AudioMapData["summary"], seconds: number): CleanupNote[] {
  const out: CleanupNote[] = [];
  if (s.snr_db !== null) {
    if (s.snr_db < 15)
      out.push({
        key: "snr",
        level: "warn",
        text: `Noisy: speech is only ${s.snr_db} dB above the background. Denoise before using clips for training.`,
      });
    else if (s.snr_db < 25)
      out.push({
        key: "snr",
        level: "warn",
        text: `Some background noise: speech is ${s.snr_db} dB above it. A light denoise would help.`,
      });
    else
      out.push({
        key: "snr",
        level: "info",
        text: `Clean: speech is ${s.snr_db} dB above the background.`,
      });
  }
  if (s.noise_floor_db !== null && s.noise_floor_db > -45)
    out.push({
      key: "floor",
      level: "warn",
      text: `The background sits at ${s.noise_floor_db} dBFS: hiss, hum or room sound is audible in pauses. Look for a steady line low in the spectrum (hum) or a bright top (hiss).`,
    });
  if (s.clipped_s >= 0.1)
    out.push({
      key: "clip",
      level: "warn",
      text: `${s.clipped_s.toFixed(1)} s at full scale (red ticks on the waveform): those peaks are likely distorted and can't be repaired well. Leave them out of clips.`,
    });
  if (s.speech_db !== null && s.speech_db < -30)
    out.push({
      key: "quiet",
      level: "warn",
      text: `Speech is quiet (${s.speech_db} dBFS): normalise the loudness of clips.`,
    });
  if (s.music >= 0.02)
    out.push({
      key: "music",
      level: s.music >= 0.1 ? "warn" : "info",
      text: `Music in ${share(s.music)} (about ${Math.round((s.music * seconds) / 60)} min): clips cut there carry music under the voice.`,
    });
  if (s.overlap >= 0.02)
    out.push({
      key: "overlap",
      level: "info",
      text: `Two voices at once in ${share(s.overlap)}: those stretches can't become single-speaker clips.`,
    });
  if (s.crowd >= 0.005)
    out.push({
      key: "crowd",
      level: "info",
      text: `Crowd, applause or cheering in ${share(s.crowd)}.`,
    });
  if (s.silence >= 0.2)
    out.push({
      key: "silence",
      level: "info",
      text: `${share(s.silence)} is near-silent: long pauses or dead air that clips can trim.`,
    });
  return out;
}
