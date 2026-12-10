import { PauseIcon, PlayIcon } from "lucide-react";
import { useSyncExternalStore } from "react";

import { Button } from "@/components/ui/button";

// one player for every list: starting a clip stops the one before
let audio: HTMLAudioElement | null = null;
let playing: string | null = null;
const listeners = new Set<() => void>();
const notify = () => listeners.forEach((l) => l());

function player(): HTMLAudioElement {
  if (!audio) {
    audio = new Audio();
    audio.addEventListener("ended", () => {
      playing = null;
      notify();
    });
  }
  return audio;
}

function toggle(src: string) {
  const a = player();
  if (playing === src) {
    a.pause();
    playing = null;
  } else {
    a.src = src;
    playing = src;
    // jsdom and some browsers return undefined or reject when nothing can play
    void Promise.resolve(a.play()).catch(() => {
      playing = null;
      notify();
    });
  }
  notify();
}

const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => listeners.delete(l);
};

type Props = { src: string; label: string };

/** Play or stop a clip in a list, without opening it. */
export function PlayButton({ src, label }: Props) {
  const isPlaying = useSyncExternalStore(subscribe, () => playing === src);
  return (
    <Button
      size="icon"
      variant={isPlaying ? "default" : "outline"}
      className="relative z-10 size-8"
      aria-label={isPlaying ? `Stop ${label}` : `Play ${label}`}
      aria-pressed={isPlaying}
      onClick={(e) => {
        e.stopPropagation();
        toggle(src);
      }}
    >
      {isPlaying ? <PauseIcon aria-hidden /> : <PlayIcon aria-hidden />}
    </Button>
  );
}
