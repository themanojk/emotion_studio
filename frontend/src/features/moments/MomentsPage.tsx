import { AudioLinesIcon, HammerIcon, RadarIcon, SparklesIcon, UsersIcon } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { toast } from "sonner";

import { useClips, useDecide, useMoments, useStartJob, type MomentDecision } from "@/api/hooks";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { QueryState } from "@/components/QueryState";
import { SaveButton } from "@/components/SaveButton";
import { TableSkeleton } from "@/components/TableSkeleton";
import { Card } from "@/components/ui/card";
import { hhmmss } from "@/lib/format";
import { isTyping } from "@/lib/isTyping";

import { AudioMap } from "./AudioMap";
import { JobStatus } from "./JobStatus";
import { MomentList } from "./MomentList";
import { MomentPlayer } from "./MomentPlayer";
import { RecordingClips } from "./RecordingClips";
import { byStrength, nextPending } from "./order";
import { play } from "./play";

/** Listen to a recording's candidate moments, answer Yes / No, and cut clips from the Yes ones. */
export function MomentsPage() {
  const sourceId = Number(useParams().sourceId);
  const { data, isPending, error } = useMoments(sourceId);
  const decide = useDecide(sourceId);
  const analyse = useStartJob(sourceId, "analyse");
  const scan = useStartJob(sourceId, "scan");
  const build = useStartJob(sourceId, "build");
  const split = useStartJob(sourceId, "split");
  const clips = useClips({ source_id: sourceId });
  const hasClips = (clips.data?.total ?? 0) > 0;
  const [chosen, setChosen] = useState<number | null>(null);
  const [autoplay, setAutoplay] = useState(false);
  const audio = useRef<HTMLAudioElement | null>(null);

  const list = useMemo(() => byStrength(data?.moments ?? []), [data?.moments]);
  const current =
    list.find((m) => m.id === chosen) ?? list.find((m) => m.decision === "pending") ?? list[0];
  const running = data?.runs.find((r) => r.status === "queued" || r.status === "running");
  const lastRun = data?.runs[0];
  const pending = list.filter((m) => m.decision === "pending").length;
  const autoYes = list.filter((m) => m.decision === "accepted" && m.decided_by === "auto").length;
  const yes = list.filter((m) => m.decision === "accepted").length;

  // say when a job finishes while the page is open
  const seen = useRef<string | null>(null);
  useEffect(() => {
    if (!lastRun) return;
    const key = `${lastRun.id}:${lastRun.status}`;
    if (seen.current && seen.current !== key && lastRun.status === "done")
      toast.success(
        lastRun.kind === "analyse"
          ? "Analysis done: Find laughs now takes seconds"
          : lastRun.kind === "find"
            ? `Scan done: ${lastRun.added ?? 0} new moments to listen to`
            : lastRun.kind === "split"
              ? `Split done: ${lastRun.added ?? 0} new speaker clips`
              : "Clips built: they are in Review",
      );
    seen.current = key;
  }, [lastRun]);

  function answer(decision: MomentDecision) {
    if (!current) return;
    decide.mutate(
      { id: current.id, decision },
      { onError: (e) => toast.error(`Not saved: ${e.message}`) },
    );
    if (decision === "pending") return;
    setAutoplay(true);
    const next = nextPending(
      list.map((m) => (m.id === current.id ? { ...m, decision } : m)),
      current.id,
    );
    if (next) setChosen(next.id);
  }

  function skip() {
    if (!current) return;
    const i = list.findIndex((m) => m.id === current.id);
    const next = list[(i + 1) % list.length];
    if (next) setChosen(next.id);
    setAutoplay(true);
  }

  // Y / N / U answer, Space plays or pauses, R replays, arrows move
  const keys = useRef<(e: KeyboardEvent) => void>(() => undefined);
  useEffect(() => {
    keys.current = (e: KeyboardEvent) => {
      const onButton = e.target instanceof HTMLButtonElement;
      if ((isTyping(e.target) && !onButton) || e.metaKey || e.ctrlKey || e.altKey) return;
      const k = e.key.toLowerCase();
      const a = audio.current;
      if (k === "y") answer("accepted");
      else if (k === "n") answer("rejected");
      else if (k === "u") answer("pending");
      else if (k === "arrowright" || k === "j") skip();
      else if (k === "arrowleft" || k === "k") {
        const i = list.findIndex((m) => m.id === current?.id);
        const prev = list[(i - 1 + list.length) % list.length];
        if (prev) setChosen(prev.id);
      } else if (k === " " && !onButton && a) {
        if (a.paused) play(a);
        else a.pause();
      } else if (k === "r" && a) {
        a.currentTime = 0;
        play(a);
      } else return;
      e.preventDefault();
    };
  });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => keys.current(e);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const analyseButton = (
    <SaveButton
      saving={analyse.isPending}
      disabled={running != null}
      title="Who speaks when across the whole recording, and the laughter scores: worked out once, then Find laughs, Build and Split reuse them"
      onClick={() => analyse.mutate(undefined, { onError: (e) => toast.error(e.message) })}
    >
      <AudioLinesIcon aria-hidden /> Analyse audio
    </SaveButton>
  );
  const scanButton = (
    <SaveButton
      variant={list.length || !data?.analysed ? "outline" : "default"}
      saving={scan.isPending}
      disabled={running != null}
      onClick={() => scan.mutate(undefined, { onError: (e) => toast.error(e.message) })}
    >
      <RadarIcon aria-hidden /> {list.length ? "Scan again" : "Find laughs"}
    </SaveButton>
  );
  const splitButton = (
    <SaveButton
      variant="outline"
      saving={split.isPending}
      disabled={running != null}
      title="Every stretch where one person speaks becomes a clip of that voice, tagged natural, smiling or laughing"
      onClick={() => split.mutate(undefined, { onError: (e) => toast.error(e.message) })}
    >
      <UsersIcon aria-hidden /> Split by speaker
    </SaveButton>
  );
  const buildButton = (
    <SaveButton
      saving={build.isPending}
      disabled={running != null || !data?.to_build}
      onClick={() => build.mutate(undefined, { onError: (e) => toast.error(e.message) })}
    >
      <HammerIcon aria-hidden />
      {data?.to_build
        ? `Build ${data.to_build} clip${data.to_build > 1 ? "s" : ""} from Yes answers`
        : "Build clips"}
    </SaveButton>
  );
  // why Build is off, in words: a disabled button alone doesn't say
  const withClip = list.filter((m) => m.decision === "accepted" && m.clips.length > 0).length;
  const buildHint = running
    ? "Build is available once the current job finishes."
    : data?.to_build
      ? null
      : yes === 0
        ? "Build turns on once you answer Yes to a moment."
        : `Nothing new to build: all ${withClip} Yes answer${withClip === 1 ? " has its clip" : "s have their clips"} already${pending ? `; ${pending} quieter moment${pending === 1 ? " is" : "s are"} optional` : ""}.`;

  return (
    <section aria-labelledby="moments-title" className="space-y-6">
      <PageHeader
        id="moments-title"
        title={data ? data.source.file_name : "Moments"}
        description={
          data
            ? `${hhmmss(data.source.duration_s ?? 0)} · ${list.length} moments · ${yes} Yes (${autoYes} by score) · ${pending} optional. Clear laughs become clips by themselves; you check each clip in Review. The quieter moments are optional: answer Yes to any you hear laughter in.`
            : undefined
        }
        actions={
          <>
            {data && !data.analysed && analyseButton}
            {scanButton}
            {splitButton}
            {buildButton}
          </>
        }
      />
      {data && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <AudioLinesIcon aria-hidden className="size-4" />
          {data.analysed
            ? `Analysed: ${data.voices ?? 0} voice${data.voices === 1 ? "" : "s"} found. Each moment shows who most likely laughs (a suggestion).`
            : "Not analysed yet. Analyse audio first: who speaks when and the laughter scores are worked out once, then finding laughs takes seconds and each laugh gets a likely speaker."}
        </p>
      )}
      {buildHint && list.length > 0 && (
        <p role="note" className="text-sm text-muted-foreground">
          {buildHint}{" "}
          {!running && withClip > 0 && (
            <Link to="/review" className="text-primary underline">
              Review the clips
            </Link>
          )}
        </p>
      )}
      {running ? (
        <JobStatus run={running} sourceId={sourceId} />
      ) : (
        lastRun?.status === "failed" && <JobStatus run={lastRun} sourceId={sourceId} />
      )}
      {lastRun?.kind === "split" && lastRun.status === "done" && !running && (
        <p className="text-sm">
          Split into {lastRun.found ?? 0} speaker clips ({lastRun.added ?? 0} new). Each voice is a
          speaker named “Voice 1 of …”: on{" "}
          <Link to="/speakers" className="text-primary underline">
            Speakers
          </Link>
          , play it and merge it into the right person. Then{" "}
          <Link to={`/clips?recording=${sourceId}`} className="text-primary underline">
            see the clips
          </Link>
          .
        </p>
      )}
      {lastRun?.kind === "build" && lastRun.status === "done" && !running && (
        <p className="text-sm">
          Clips were built.{" "}
          <Link to="/review" className="text-primary underline">
            Review them
          </Link>
          .
        </p>
      )}
      {data?.analysed && (
        <AudioMap
          sourceId={sourceId}
          moments={list}
          onPickMoment={(id) => {
            setChosen(id);
            setAutoplay(true);
          }}
        />
      )}
      <QueryState isPending={isPending} error={error} skeleton={<TableSkeleton rows={6} />}>
        {list.length === 0 ? (
          hasClips ? null : (
            <Card>
              <EmptyState icon={SparklesIcon} title="No moments yet">
                Scan the recording: the detector listens once (a few minutes for an hour of audio)
                and lists the moments most likely to be laughter, quiet chuckles included.
              </EmptyState>
            </Card>
          )
        ) : (
          <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1fr)_420px]">
            <MomentList
              moments={list}
              currentId={current?.id ?? null}
              onPick={(id) => {
                setChosen(id);
                setAutoplay(true);
              }}
            />
            <aside aria-label="Current moment" className="xl:sticky xl:top-20">
              {current && data && (
                <MomentPlayer
                  moment={current}
                  threshold={data.threshold}
                  autoplay={autoplay}
                  onAnswer={answer}
                  onSkip={skip}
                  audioRef={audio}
                />
              )}
              {pending === 0 && (
                <p className="mt-3 text-sm text-muted-foreground">
                  Every moment has an answer.{" "}
                  {data?.to_build ? "Build the clips from the Yes answers." : ""}
                </p>
              )}
            </aside>
          </div>
        )}
      </QueryState>
      <RecordingClips sourceId={sourceId} />
    </section>
  );
}
