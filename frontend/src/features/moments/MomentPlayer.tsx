import { CheckIcon, RotateCcwIcon, SkipForwardIcon, XIcon } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link } from "react-router";

import { momentAudioUrl } from "@/api/client";
import type { Moment, MomentDecision } from "@/api/hooks";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Kbd } from "@/components/ui/kbd";
import { hhmmss } from "@/lib/format";

import { DecisionBadge } from "./DecisionBadge";
import { play } from "./play";

const PAD_S = 4; // the snippet starts this long before the moment (services/moments.py)

type Props = {
  moment: Moment;
  threshold: number;
  autoplay: boolean;
  onAnswer: (decision: MomentDecision) => void;
  onSkip: () => void;
  audioRef: React.RefObject<HTMLAudioElement | null>;
};

/** The moment being answered: its snippet, how strongly the detector heard it, and Yes / No. */
export function MomentPlayer({ moment, threshold, autoplay, onAnswer, onSkip, audioRef }: Props) {
  const local = useRef<HTMLAudioElement | null>(null);
  const lead = Math.min(PAD_S, moment.start_s);
  const strength = Math.min(100, Math.round((moment.score / Math.max(threshold, 0.0001)) * 50));
  const noisy = (moment.music ?? 0) > 0.3 || (moment.crowd ?? 0) > 0.3;

  useEffect(() => {
    if (autoplay) play(local.current);
  }, [moment.id, autoplay]);

  return (
    <Card className="ring-primary/30">
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
        <CardTitle className="flex items-center gap-2 text-base">
          Is this laughter?
          <DecisionBadge decision={moment.decision} decidedBy={moment.decided_by} />
        </CardTitle>
        <span className="font-mono text-sm text-muted-foreground">at {hhmmss(moment.at_s)}</span>
      </CardHeader>
      <CardContent className="space-y-4">
        {/* eslint-disable-next-line jsx-a11y/media-has-caption -- a raw snippet has no transcript
            yet; the words are reviewed on the clip page once a clip is cut */}
        <audio
          key={moment.id}
          ref={(el) => {
            local.current = el;
            audioRef.current = el;
          }}
          controls
          preload="auto"
          src={momentAudioUrl(moment.id)}
          className="w-full"
          aria-label={`Snippet around ${hhmmss(moment.at_s)}`}
        />
        <p className="text-xs text-muted-foreground">
          The laugh should come about {lead.toFixed(0)} s in; the snippet has a few seconds either
          side.
        </p>
        <div className="space-y-1">
          <div className="flex justify-between text-xs text-muted-foreground">
            <span>Detector score {moment.score.toFixed(3)}</span>
            <span>{moment.below_threshold ? "below the threshold" : "over the threshold"}</span>
          </div>
          <div className="h-1.5 rounded-full bg-muted">
            <div
              className="h-full rounded-full bg-[var(--label-laughing-words)]"
              style={{ width: `${Math.max(3, strength)}%` }}
            />
          </div>
          {noisy && (
            <Badge variant="outline" className="mt-1">
              music or crowd noise around it
            </Badge>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => onAnswer("accepted")} aria-keyshortcuts="Y">
            <CheckIcon aria-hidden /> Yes, laughter <Kbd>Y</Kbd>
          </Button>
          <Button variant="outline" onClick={() => onAnswer("rejected")} aria-keyshortcuts="N">
            <XIcon aria-hidden /> No <Kbd>N</Kbd>
          </Button>
          <Button variant="ghost" onClick={onSkip} aria-keyshortcuts="ArrowRight">
            <SkipForwardIcon aria-hidden /> Skip <Kbd>→</Kbd>
          </Button>
          {moment.decision !== "pending" && (
            <Button variant="ghost" onClick={() => onAnswer("pending")} aria-keyshortcuts="U">
              <RotateCcwIcon aria-hidden /> Undo <Kbd>U</Kbd>
            </Button>
          )}
        </div>
        <p className="text-xs text-muted-foreground">
          <Kbd>Space</Kbd> plays or pauses, <Kbd>R</Kbd> replays. Each answer is saved at once and
          the next moment plays.
        </p>
        {moment.clips.length > 0 && (
          <p className="text-sm">
            Clip{moment.clips.length > 1 ? "s" : ""}:{" "}
            {moment.clips.map((c) => (
              <Link key={c.id} to={`/review/${c.id}`} className="mr-2 text-primary underline">
                {c.display_number}
              </Link>
            ))}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
