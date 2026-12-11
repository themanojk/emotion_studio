import { useState } from "react";
import {
  usePrepareTraining,
  useRemoteConfiguration,
  useTrainingJobs,
  useTrainingRecordings,
} from "@/api/hooks";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { CheckpointPanel } from "./CheckpointPanel";
import { TrainingPagination } from "./TrainingPagination";
import { TrainingRunCard } from "./TrainingRunCard";
import { TrainingProgressSheet } from "./TrainingProgressSheet";
import { trainingDuration } from "./trainingDuration";

const filters = [
  { id: "all", label: "All" },
  { id: "needs_reviewed_clips", label: "Needs review" },
  { id: "ready", label: "Ready for training" },
  { id: "trained", label: "Training done" },
] as const;

const recordingStatuses: Record<string, { label: string; color: string }> = {
  needs_reviewed_clips: {
    label: "Needs review",
    color:
      "border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-200",
  },
  ready: {
    label: "Ready for training",
    color:
      "border-blue-300 bg-blue-50 text-blue-900 dark:border-blue-700 dark:bg-blue-950 dark:text-blue-200",
  },
  partly_trained: {
    label: "Partly trained",
    color:
      "border-blue-300 bg-blue-50 text-blue-900 dark:border-blue-700 dark:bg-blue-950 dark:text-blue-200",
  },
  trained: {
    label: "Training done",
    color:
      "border-emerald-300 bg-emerald-50 text-emerald-900 dark:border-emerald-700 dark:bg-emerald-950 dark:text-emerald-200",
  },
};

const initialTexts = [
  "सुबह की हल्की धूप में जब मैं घर से बाहर निकला, तो गली के मोड़ पर चाय की दुकान खुल चुकी थी। लोगों की छोटी छोटी बातें सुनकर लगा कि हर साधारण दिन में भी कोई नई कहानी छिपी होती है।",
  "कल हमने सोचा कि इस बार खाना बाहर से मंगाने के बजाय खुद बनाएँगे। सब्ज़ी काटने तक तो पूरा आत्मविश्वास था, लेकिन मसालों की बारी आते ही सबको अचानक अपनी अपनी माँ की याद आने लगी।",
  "किसी नए काम की शुरुआत करते समय सब कुछ जानना ज़रूरी नहीं होता। थोड़ा धैर्य, रोज़ की छोटी कोशिश और गलतियों से सीखने की इच्छा हो, तो मुश्किल रास्ता भी धीरे धीरे आसान लगने लगता है।",
];

export function TrainingPanel() {
  const config = useRemoteConfiguration();
  const [progressJobId, setProgressJobId] = useState<string | null>(null);
  const [recordingPage, setRecordingPage] = useState(1);
  const [runPage, setRunPage] = useState(1);
  const [filter, setFilter] = useState<string>("all");
  const [project, setProject] = useState(0);
  const projectId = project || config.data?.projects[0]?.id || 0;
  const catalog = useTrainingRecordings(projectId),
    jobs = useTrainingJobs(projectId),
    prepare = usePrepareTraining();
  const [selected, setSelected] = useState<number[]>([]),
    [speaker, setSpeaker] = useState(0),
    [epochs, setEpochs] = useState(1),
    [texts, setTexts] = useState(initialTexts);
  const voices = [
    ...new Map(
      (catalog.data ?? []).flatMap((r) => r.speakers.map((v) => [v.id, v] as const)),
    ).values(),
  ];
  const speakerId = speaker;
  const matches = (status: string, value: string) =>
    value === "all" || status === value || (value === "ready" && status === "partly_trained");
  const recordings = (catalog.data ?? []).filter((record) => matches(record.status, filter));
  const page = Math.min(recordingPage, Math.max(1, Math.ceil(recordings.length / 10)));
  const runs = jobs.data ?? [];
  const currentRunPage = Math.min(runPage, Math.max(1, Math.ceil(runs.length / 6)));
  const eligible = recordings
    .filter((r) => r.speakers.some((v) => v.id === speakerId && v.eligible_clips > 0))
    .map((r) => r.id);
  const selectedVoices = (catalog.data ?? [])
    .filter((record) => selected.includes(record.id))
    .flatMap((record) => record.speakers.filter((voice) => voice.id === speakerId));
  const selectedClips = selectedVoices.reduce((total, voice) => total + voice.eligible_clips, 0);
  const selectedSeconds = selectedVoices.reduce(
    (total, voice) => total + voice.eligible_audio_seconds,
    0,
  );
  return (
    <div className="space-y-7">
      <div className="flex flex-wrap items-center gap-3">
        <Label htmlFor="training-project">Project</Label>
        <select
          id="training-project"
          className="rounded-md border bg-background px-3 py-2"
          value={projectId}
          onChange={(e) => {
            setProject(Number(e.target.value));
            setProgressJobId(null);
            setRecordingPage(1);
            setRunPage(1);
            setSelected([]);
            setSpeaker(0);
          }}
        >
          {config.data?.projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
        <Label htmlFor="training-speaker">Voice to train</Label>
        <select
          id="training-speaker"
          className="rounded-md border bg-background px-3 py-2"
          value={speakerId}
          onChange={(e) => {
            setSpeaker(Number(e.target.value));
            setSelected([]);
          }}
        >
          <option value={0}>Choose a voice</option>
          {voices.map((v) => (
            <option key={v.id} value={v.id}>
              {v.name}
            </option>
          ))}
        </select>
      </div>
      <div className="grid items-start gap-5 lg:grid-cols-2">
        <section className="space-y-3">
          <h2 className="text-xl font-semibold">Select training recordings</h2>
          <p className="text-sm text-muted-foreground">
            Choose multiple source recordings. Their eligible clips, annotations and storage paths
            are resolved automatically. Trained recordings remain selectable for another run.
          </p>
          <div
            className="flex flex-wrap gap-2"
            role="group"
            aria-label="Filter training recordings"
          >
            {filters.map((item) => (
              <Button
                key={item.id}
                type="button"
                size="sm"
                variant={filter === item.id ? "default" : "outline"}
                aria-pressed={filter === item.id}
                onClick={() => {
                  setFilter(item.id);
                  setRecordingPage(1);
                }}
              >
                {item.label} (
                {(catalog.data ?? []).filter((r) => matches(r.status, item.id)).length})
              </Button>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={!eligible.length || eligible.length > 100}
              onClick={() => setSelected(eligible)}
            >
              Select all eligible ({eligible.length})
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={!selected.length}
              onClick={() => setSelected([])}
            >
              Clear selection
            </Button>
            <span className="text-sm text-muted-foreground">
              {selected.length} selected · all pages in this filter · up to 100 per run
            </span>
          </div>
          {catalog.isPending && <p role="status">Loading training recordings…</p>}
          {catalog.error && <p role="alert">{catalog.error.message}</p>}
          <div
            className="max-h-96 space-y-2 overflow-y-auto rounded-lg border p-3"
            role="region"
            aria-label="Available training recordings"
          >
            {catalog.isSuccess && recordings.length === 0 && (
              <p className="text-sm text-muted-foreground">No recordings in this category.</p>
            )}
            {recordings.slice((page - 1) * 10, page * 10).map((record) => {
              const voice = record.speakers.find((v) => v.id === speakerId);
              const count = voice?.eligible_clips ?? 0;
              const seconds = voice?.eligible_audio_seconds ?? 0;
              const recordingSeconds = record.speakers.reduce(
                (total, item) => total + item.eligible_audio_seconds,
                0,
              );
              const recordingClips = record.speakers.reduce(
                (total, item) => total + item.eligible_clips,
                0,
              );
              return (
                <label key={record.id} className="flex items-start gap-3 rounded-md border p-3">
                  <input
                    aria-label={`Select ${record.file_name} for training`}
                    type="checkbox"
                    className="mt-1"
                    checked={selected.includes(record.id)}
                    disabled={!count || (!selected.includes(record.id) && selected.length >= 100)}
                    onChange={(e) =>
                      setSelected(
                        e.target.checked
                          ? [...selected, record.id]
                          : selected.filter((id) => id !== record.id),
                      )
                    }
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block break-words text-sm font-medium">
                      {record.file_name}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {recordingClips} eligible clips · {trainingDuration(recordingSeconds)} across
                      voices
                    </span>
                    <span className="block text-xs text-muted-foreground">
                      {!speakerId
                        ? "Choose a voice to see what will be included in training."
                        : count
                          ? `${count} clips · ${trainingDuration(seconds)} for ${voice?.name}`
                          : "No eligible clips assigned to the selected voice."}
                    </span>
                    <span
                      className={`ml-2 inline-block rounded-full border px-2 py-0.5 text-xs font-medium ${recordingStatuses[record.status]?.color ?? "bg-muted text-muted-foreground"}`}
                    >
                      {recordingStatuses[record.status]?.label ??
                        record.status.replaceAll("_", " ")}
                    </span>
                  </span>
                </label>
              );
            })}
            {catalog.data?.length === 0 && <p>No recordings in this project yet.</p>}
          </div>
          <TrainingPagination
            name="Recordings"
            total={recordings.length}
            page={page}
            size={10}
            onChange={setRecordingPage}
          />
        </section>
        <Card className="gap-3 p-4">
          <h3 className="font-semibold">Prepare selected training</h3>
          <p className="text-sm">
            <strong className="block" aria-live="polite">
              {selected.length} recordings · {selectedClips} eligible clips ·{" "}
              {trainingDuration(selectedSeconds)} eligible training audio
            </strong>
            Duration counts only eligible clips for the selected voice, once per clip. Preparation
            validates and stages data without allocating a GPU. A separate Start paid training
            button appears when ready.
          </p>
          <details>
            <summary className="cursor-pointer text-sm font-medium">
              Training settings and comparison texts
            </summary>
            <div className="space-y-3 pt-3">
              <Label htmlFor="training-epochs">Passes through all selected clips</Label>
              <input
                id="training-epochs"
                type="number"
                min={1}
                max={100}
                value={epochs}
                onChange={(e) => setEpochs(Number(e.target.value))}
                className="w-full rounded border bg-background p-2"
              />
              {texts.map((text, i) => (
                <div key={i}>
                  <Label htmlFor={`training-text-${i}`}>Comparison sentence {i + 1}</Label>
                  <textarea
                    id={`training-text-${i}`}
                    maxLength={500}
                    value={text}
                    onChange={(e) => setTexts(texts.map((t, n) => (n === i ? e.target.value : t)))}
                    className="min-h-24 w-full rounded border bg-background p-2"
                  />
                </div>
              ))}
            </div>
          </details>
          <Button
            disabled={
              !selected.length || !speakerId || prepare.isPending || texts.some((t) => !t.trim())
            }
            onClick={() =>
              prepare.mutate(
                {
                  project_id: projectId,
                  source_ids: selected,
                  speaker_id: speakerId,
                  epochs,
                  batch_size: 4,
                  checkpoint_every: 100,
                  sample_texts: texts,
                },
                { onSuccess: (job) => setProgressJobId(job.id) },
              )
            }
          >
            {prepare.isPending ? "Preparing request…" : "Prepare selected for training"}
          </Button>
          {prepare.error && <p role="alert">{prepare.error.message}</p>}
          {prepare.isSuccess && (
            <p role="status">Training preparation queued below. No paid compute started.</p>
          )}
        </Card>
      </div>
      <CheckpointPanel key={projectId} projectId={projectId} />
      <section className="space-y-4" aria-labelledby="training-runs-title">
        <h2 id="training-runs-title" className="text-xl font-semibold">
          Training and test runs ({runs.length})
        </h2>
        {jobs.error && <p role="alert">{jobs.error.message}</p>}
        <div className="grid items-start gap-4 xl:grid-cols-2">
          {runs.slice((currentRunPage - 1) * 6, currentRunPage * 6).map((job) => (
            <TrainingRunCard
              key={job.id}
              job={job}
              onOpenProgress={() => setProgressJobId(job.id)}
            />
          ))}
        </div>
        <TrainingPagination
          name="Runs"
          total={runs.length}
          page={currentRunPage}
          size={6}
          onChange={setRunPage}
        />
      </section>
      <TrainingProgressSheet
        jobId={progressJobId}
        job={runs.find((job) => job.id === progressJobId)}
        error={jobs.error?.message}
        onClose={() => setProgressJobId(null)}
      />
    </div>
  );
}
