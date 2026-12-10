import { useCallback, useState, type RefObject } from "react";

import type { ClipDetail } from "@/api/hooks";

import { AudioSection } from "./AudioSection";
import { ClipHeader } from "./ClipHeader";
import { DecisionSection } from "./DecisionSection";
import { EligibilityCard } from "./EligibilityCard";
import { HistoryCard } from "./HistoryCard";
import type { QualityValues } from "./quality";
import { QualitySection } from "./QualitySection";
import { QuickReviewCard } from "./QuickReviewCard";
import { RightsSection } from "./RightsSection";
import { SpeakerSection } from "./SpeakerSection";
import type { DraftSpan } from "./spans";
import { TranscriptSection } from "./TranscriptSection";
import type { PlayerControls } from "./Waveform";
import { WordsSection } from "./WordsSection";

type Props = {
  clip: ClipDetail;
  query: string;
  playerRef: RefObject<PlayerControls | null>;
  onReload: () => void;
  onNext: () => void;
};

function goTo(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

/** One clip's review: the cards, plus what is on screen in them (saved or not) for the quick
 * "Approve as heard". Mounted per clip, so unsaved input never leaks into the next clip. */
export function ClipWorkspace({ clip, query, playerRef, onReload, onNext }: Props) {
  const t = clip.record.transcript;
  const [spans, setSpans] = useState<DraftSpan[]>([]);
  const [text, setText] = useState(t.verbatim_text ?? t.draft_text);
  const [langs, setLangs] = useState<string[]>(
    clip.record.language.verified ?? clip.record.language.requested,
  );
  const [quality, setQuality] = useState<QualityValues | null>(null);
  const onTranscript = useCallback((x: string, l: string[]) => {
    setText(x);
    setLangs(l);
  }, []);

  return (
    <div className="space-y-6">
      <ClipHeader clip={clip} query={query} />
      <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1fr)_400px]">
        <div className="min-w-0 space-y-6">
          <AudioSection
            clip={clip}
            onPlayer={(c) => {
              playerRef.current = c;
            }}
            onReload={onReload}
            onDraft={setSpans}
          />
          <WordsSection
            words={clip.record.transcript.words}
            onSeek={(s) => playerRef.current?.seek(s)}
          />
          <TranscriptSection clip={clip} onReload={onReload} onDraft={onTranscript} />
          {clip.revisions.length > 0 && <HistoryCard revisions={clip.revisions} />}
        </div>
        <aside
          aria-label="Review panel"
          className="space-y-6 xl:sticky xl:top-20 xl:max-h-[calc(100svh-6rem)] xl:overflow-y-auto xl:pr-1"
        >
          <QuickReviewCard
            clip={clip}
            spans={spans}
            text={text}
            languages={langs}
            quality={quality}
            onReload={onReload}
            onDone={onNext}
            onReject={() => goTo("decision-title")}
          />
          <EligibilityCard problems={clip.eligibility_problems} />
          <SpeakerSection clip={clip} onReload={onReload} />
          <QualitySection clip={clip} onReload={onReload} onDraft={setQuality} />
          <RightsSection clip={clip} onReload={onReload} />
          <DecisionSection clip={clip} onReload={onReload} />
        </aside>
      </div>
    </div>
  );
}
