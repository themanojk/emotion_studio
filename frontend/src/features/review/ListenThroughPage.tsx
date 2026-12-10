import { HeadphonesIcon, PauseIcon, PlayIcon, SkipForwardIcon, XIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { toast } from "sonner";

import { clipAudioUrl } from "@/api/client";
import { useClip, useClipEdit, useClips, type ClipDetail } from "@/api/hooks";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Kbd } from "@/components/ui/kbd";
import { Progress } from "@/components/ui/progress";
import { hhmmss, labelName, speakerName } from "@/lib/format";
import { isTyping } from "@/lib/isTyping";

import { asHeard } from "./listen";

// rejection reasons named in collection rules section 2, plus the commonest one here
const REASONS = [
  "no laughter",
  "background laughter",
  "overlapping voices",
  "cut-off words",
  "unintelligible",
  "music",
];
const GRACE_MS = 1500; // after a clip ends: time to press N before it is approved

type Tally = { approved: number; rejected: number; skipped: number };

/** Hands-free review: each clip plays, and once it has been heard to the end it is approved as
 * heard, unless you press N (with a reason) or S. A person still listens to every clip; nothing
 * is approved unheard (a hidden tab pauses). */
export function ListenThroughPage() {
  const navigate = useNavigate();
  // ?status=spot_check goes through the machine-approved clips picked for a person instead
  const spot = useSearchParams()[0].get("status") === "spot_check";
  const queue = useClips({ status: spot ? "spot_check" : "to_review" });
  // the clips to go through, fixed when the page opens (the queue shrinks as they are approved)
  const [ids, setIds] = useState<number[] | null>(null);
  if (ids === null && queue.data) setIds(queue.data.items.map((c) => c.id));
  const [index, setIndex] = useState(0);
  const [tally, setTally] = useState<Tally>({ approved: 0, rejected: 0, skipped: 0 });
  const id = ids?.[index];
  const { data: clip } = useClip(id ?? 0, {});
  const ready = clip && clip.id === id ? clip : undefined;

  if (ids && index >= ids.length)
    return <Done tally={tally} total={ids.length} onBack={() => void navigate("/review")} />;
  return (
    <section aria-labelledby="listen-title" className="space-y-6">
      <PageHeader
        id="listen-title"
        title={spot ? "Spot check" : "Listen through"}
        description={
          (spot ? "Machine-approved clips picked for a person. " : "") +
          "Each clip plays by itself. When it ends it is approved as heard (laughter as marked, text and speaker as proposed) and the next one starts. Press N to reject it instead, S to leave it for later."
        }
        actions={
          <Button variant="outline" onClick={() => void navigate("/review")}>
            <XIcon aria-hidden /> Stop
          </Button>
        }
      />
      {ids && ids.length === 0 ? (
        <Card>
          <EmptyState icon={HeadphonesIcon} title="Nothing to listen to">
            Every clip has a decision.
          </EmptyState>
        </Card>
      ) : (
        <>
          <div className="space-y-1.5">
            <div className="flex justify-between text-sm text-muted-foreground">
              <span>
                Clip {Math.min(index + 1, ids?.length ?? 0)} of {ids?.length ?? "…"}
              </span>
              <span aria-live="polite">
                {tally.approved} approved · {tally.rejected} rejected · {tally.skipped} left for
                later
              </span>
            </div>
            <Progress value={ids?.length ? (100 * index) / ids.length : 0} aria-label="Progress" />
          </div>
          {ready ? (
            <Player
              key={ready.id}
              clip={ready}
              onNext={(outcome) => {
                setTally((t) => ({ ...t, [outcome]: t[outcome] + 1 }));
                setIndex((i) => i + 1);
              }}
            />
          ) : (
            <Card>
              <CardContent className="py-10 text-center text-sm text-muted-foreground">
                Loading the clip…
              </CardContent>
            </Card>
          )}
        </>
      )}
    </section>
  );
}

type PlayerProps = { clip: ClipDetail; onNext: (outcome: keyof Tally) => void };

function Player({ clip, onNext }: PlayerProps) {
  const rec = clip.record;
  const audio = useRef<HTMLAudioElement>(null);
  const approve = useClipEdit("approve", clip.id);
  const reject = useClipEdit("review", clip.id);
  const [paused, setPaused] = useState(false);
  const [ended, setEnded] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const { body, blocked } = asHeard(clip);
  const busy = approve.isPending || reject.isPending;
  const speaker =
    clip.speakers.find((s) => s.key === rec.speaker.speaker_id) ?? clip.proposed_speaker;
  const laughs = rec.delivery.machine_suggestions.length;

  // the latest values, for the timer below (which must not restart on every render)
  const latest = useRef({ body, blocked, onNext, approve, number: rec.display_number });
  useEffect(() => {
    latest.current = { body, blocked, onNext, approve, number: rec.display_number };
  });

  // heard to the end: approve after a short grace, unless N, S or a pause came first
  useEffect(() => {
    if (!ended || rejecting || paused) return;
    const { body: b, blocked: why, onNext: next, number } = latest.current;
    if (why || !b) {
      toast.warning(`Clip ${number} left for later: ${why ?? "it cannot be approved as heard"}`);
      next("skipped");
      return;
    }
    const t = setTimeout(
      () =>
        latest.current.approve.mutate(b, {
          onSuccess: () => latest.current.onNext("approved"),
          onError: (e) => {
            toast.error(`Clip ${number} not approved: ${e.message}`);
            latest.current.onNext("skipped");
          },
        }),
      GRACE_MS,
    );
    return () => clearTimeout(t);
  }, [ended, rejecting, paused]);

  // nothing is approved unheard: a hidden tab pauses the clip
  useEffect(() => {
    const onHide = () => {
      if (document.hidden) audio.current?.pause();
    };
    document.addEventListener("visibilitychange", onHide);
    return () => document.removeEventListener("visibilitychange", onHide);
  }, []);

  function toggle() {
    const a = audio.current;
    if (!a) return;
    if (a.paused) {
      if (ended) {
        a.currentTime = 0;
        setEnded(false);
      }
      void Promise.resolve(a.play()).catch(() => setPaused(true));
    } else a.pause();
  }

  function rejectWith(reason: string) {
    reject.mutate(
      { revision: rec.review.revision, status: "rejected", reasons: [reason], second: false },
      {
        onSuccess: () => {
          toast.success(`Clip ${rec.display_number} rejected: ${reason}`);
          onNext("rejected");
        },
        onError: (e) => toast.error(`Not rejected: ${e.message}`),
      },
    );
  }

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (isTyping(e.target) || e.metaKey || e.ctrlKey || e.altKey || busy) return;
      const k = e.key.toLowerCase();
      if (k === " ") {
        e.preventDefault();
        toggle();
      } else if (k === "n") {
        setRejecting(true);
        audio.current?.pause();
      } else if (k === "s") onNext("skipped");
      else if (k === "escape" && rejecting) setRejecting(false);
      else if (rejecting && /^[1-6]$/.test(k)) rejectWith(REASONS[Number(k) - 1] ?? "no laughter");
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  return (
    <Card>
      <CardContent className="space-y-5">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-lg font-semibold">
            Clip {rec.display_number}{" "}
            <span className="text-sm font-normal text-muted-foreground">
              {rec.source.file_name} at {hhmmss(rec.source.start_seconds)} ·{" "}
              {rec.audio.duration_seconds.toFixed(1)} s
            </span>
          </h2>
          <Link to={`/review/${clip.id}`} className="text-sm text-primary underline">
            Open to edit
          </Link>
        </div>
        {/* eslint-disable-next-line jsx-a11y/media-has-caption -- the transcript is shown below */}
        <audio
          ref={audio}
          src={clipAudioUrl(clip.id, "wav")}
          autoPlay
          controls
          className="w-full"
          onPlay={() => {
            setPaused(false);
            setEnded(false);
          }}
          onPause={() => setPaused(true)}
          onEnded={() => {
            setPaused(false);
            setEnded(true);
          }}
        />
        <p lang="hi" className="text-lg leading-relaxed">
          {rec.transcript.verbatim_text ?? rec.transcript.draft_text}
        </p>
        <div className="flex flex-wrap gap-2 text-sm">
          <Badge variant="outline">
            Speaker: {speaker ? speakerName(speaker) : "none proposed"}
          </Badge>
          <Badge variant="outline">
            {laughs > 0
              ? `Laughter marked (${laughs})`
              : `${labelName("neutral")}: no laughter heard by the detector`}
          </Badge>
        </div>
        <p className="text-sm" aria-live="polite">
          {busy
            ? "Saving…"
            : rejecting
              ? "Why is it rejected? Press a number, or Escape to go back."
              : ended
                ? blocked
                  ? `Can't approve as heard: ${blocked}. Leaving it for later.`
                  : "Heard to the end: approving…"
                : paused
                  ? "Paused: press Space to listen on. Nothing is approved until the clip is heard to the end."
                  : "Listening…"}
        </p>
        {rejecting ? (
          <div className="flex flex-wrap gap-2">
            {REASONS.map((r, i) => (
              <Button
                key={r}
                variant="outline"
                size="sm"
                onClick={() => rejectWith(r)}
                disabled={busy}
              >
                <Kbd>{i + 1}</Kbd> {r}
              </Button>
            ))}
            <Button variant="ghost" size="sm" onClick={() => setRejecting(false)}>
              Back
            </Button>
          </div>
        ) : (
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={toggle} aria-keyshortcuts="Space">
              {paused || ended ? <PlayIcon aria-hidden /> : <PauseIcon aria-hidden />}
              {paused || ended ? "Play" : "Pause"} <Kbd>Space</Kbd>
            </Button>
            <Button
              variant="outline"
              onClick={() => {
                setRejecting(true);
                audio.current?.pause();
              }}
              aria-keyshortcuts="N"
            >
              <XIcon aria-hidden /> Reject <Kbd>N</Kbd>
            </Button>
            <Button variant="ghost" onClick={() => onNext("skipped")} aria-keyshortcuts="S">
              <SkipForwardIcon aria-hidden /> Later <Kbd>S</Kbd>
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function Done({ tally, total, onBack }: { tally: Tally; total: number; onBack: () => void }) {
  return (
    <Card>
      <EmptyState
        icon={HeadphonesIcon}
        title={`Listened to all ${total}`}
        action={<Button onClick={onBack}>Back to Review</Button>}
      >
        {tally.approved} approved, {tally.rejected} rejected, {tally.skipped} left for later.
      </EmptyState>
    </Card>
  );
}
