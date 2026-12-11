import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, fileSha256, uploadWithProgress } from "./client";
import type { components, operations } from "./schema";

export type Schemas = components["schemas"];
export type DatasetStats = Schemas["DatasetStats"];
export type Source = Schemas["SourceOut"];
export type User = Schemas["UserOut"];
export type ClipSummary = Schemas["ClipSummary"];
export type Machine = Schemas["Machine"];
export type ClipDetail = Schemas["ClipDetail"];
export type ClipRecord = Schemas["Record"];
export type SpanIn = Schemas["SpanIn"];
export type ReviewStatus = Schemas["ReviewEdit"]["status"];
export type SpeakerSummary = Schemas["SpeakerSummary"];
export type RemoteJob = Schemas["RemoteJobOut"];

export function useRemoteJobs() {
  return useQuery({
    queryKey: ["remote-jobs"],
    refetchInterval: 5000,
    refetchIntervalInBackground: true,
    queryFn: () => unwrap(api.GET("/api/v1/remote-jobs")),
  });
}

/** The shared GPU and CPU machines (working, or stopped in the last half hour) and their queues. */
export function useMachines() {
  return useQuery({
    queryKey: ["remote-machines"],
    refetchInterval: (q) =>
      q.state.data?.some((m) => !["stopped", "failed"].includes(m.phase)) ? 5000 : 30000,
    queryFn: () => unwrap(api.GET("/api/v1/remote-jobs/machines")),
  });
}

export function useRemoteConfiguration() {
  return useQuery({
    queryKey: ["remote-configuration"],
    refetchInterval: 15000,
    queryFn: () => unwrap(api.GET("/api/v1/remote-jobs/configuration")),
  });
}

export function useRemoteRecordings(projectId: number) {
  return useQuery({
    queryKey: ["remote-recordings", projectId],
    enabled: projectId > 0,
    refetchInterval: 15000,
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/remote-jobs/recordings", { params: { query: { project_id: projectId } } }),
      ),
  });
}

export function useReprocessRemoteJob() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(
        api.POST("/api/v1/remote-jobs/{job_id}/reprocess", { params: { path: { job_id: id } } }),
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["remote-jobs"] });
      await client.invalidateQueries({ queryKey: ["remote-recordings"] });
    },
  });
}

export function useCreateRemoteJob() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["RemoteJobCreate"]) =>
      unwrap(api.POST("/api/v1/remote-jobs", { body })),
    onSuccess: () => client.invalidateQueries({ queryKey: ["remote-jobs"] }),
  });
}

export function useRemoteJobAction() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, action }: { id: string; action: "start" | "cancel" }) =>
      action === "start"
        ? unwrap(
            api.POST("/api/v1/remote-jobs/{job_id}/start", { params: { path: { job_id: id } } }),
          )
        : unwrap(
            api.POST("/api/v1/remote-jobs/{job_id}/cancel", { params: { path: { job_id: id } } }),
          ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["remote-jobs"] }),
  });
}

/** An API error with its HTTP status, so pages can tell "changed elsewhere" (409) apart. */
export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

type Result<T> = { data?: T; error?: unknown; response: Response };

async function unwrap<T>(p: Promise<Result<T>>): Promise<T> {
  const { data, error, response } = await p;
  if (error !== undefined || data === undefined) {
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((d: { msg?: string }) => d.msg ?? "invalid value").join("; ")
          : "Request failed";
    throw new ApiError(message, response.status);
  }
  return data;
}

export function useStats(project?: string) {
  return useQuery({
    queryKey: ["stats", project],
    queryFn: () => unwrap(api.GET("/api/v1/stats", { params: { query: { project } } })),
  });
}

/** The dashboard's working view: recordings, speakers, reviewers, activity, jobs. */
export function useDashboard(project?: string) {
  return useQuery({
    queryKey: ["dashboard", project],
    queryFn: () => unwrap(api.GET("/api/v1/dashboard", { params: { query: { project } } })),
  });
}

export function useSources() {
  return useQuery({
    queryKey: ["sources"],
    queryFn: () => unwrap(api.GET("/api/v1/sources")),
    // while a recording is being processed, keep its progress current
    refetchInterval: (q) =>
      q.state.data?.some((s) => s.progress?.state === "queued" || s.progress?.state === "running")
        ? 3000
        : false,
  });
}

export function useUsers() {
  return useQuery({
    queryKey: ["users"],
    queryFn: () => unwrap(api.GET("/api/v1/users")),
    staleTime: Infinity,
  });
}

/** Queue filter, shared by the queue and the clip page (for previous / next). */
export type QueueStatus = NonNullable<
  NonNullable<operations["list_clips_api_v1_clips_get"]["parameters"]["query"]>["status"]
>;
export type ClipFilter = {
  /** A review status, or "to_review" (draft and needs correction); undefined means every clip. */
  status?: QueueStatus;
  has_suggestion?: boolean;
  speaker_id?: number;
  source_id?: number;
  /** only training-ready (true) or only not (false) */
  eligible?: boolean;
  /** words in the reviewed or the machine transcript */
  text?: string;
};

/** Clips matching `filter`: the first 500, or one `page` of them (the previous page stays on
 * screen while the next one loads). */
export function useClips(filter: ClipFilter, page?: { limit: number; offset: number }) {
  return useQuery({
    queryKey: ["clips", filter, page ?? null],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/clips", {
          params: { query: { ...filter, limit: page?.limit ?? 500, offset: page?.offset ?? 0 } },
        }),
      ),
    placeholderData: page ? keepPreviousData : undefined,
  });
}

export function useClip(clipId: number, filter: ClipFilter) {
  return useQuery({
    queryKey: ["clip", clipId, filter],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/clips/{clip_id}", {
          params: { path: { clip_id: clipId }, query: filter },
        }),
      ),
  });
}

type Bodies = {
  spans: Schemas["SpansEdit"];
  transcript: Schemas["TranscriptEdit"];
  speaker: Schemas["SpeakerEdit"];
  quality: Schemas["QualityEdit"];
  rights: Schemas["RightsEdit"];
  review: Schemas["ReviewEdit"];
  approve: Schemas["ApproveEdit"];
};

function put<K extends keyof Bodies>(part: K, clipId: number, body: Bodies[K]) {
  const path = { params: { path: { clip_id: clipId } } };
  switch (part) {
    case "spans":
      return api.PUT("/api/v1/clips/{clip_id}/spans", { ...path, body: body as Bodies["spans"] });
    case "transcript":
      return api.PUT("/api/v1/clips/{clip_id}/transcript", {
        ...path,
        body: body as Bodies["transcript"],
      });
    case "speaker":
      return api.PUT("/api/v1/clips/{clip_id}/speaker", {
        ...path,
        body: body as Bodies["speaker"],
      });
    case "quality":
      return api.PUT("/api/v1/clips/{clip_id}/quality", {
        ...path,
        body: body as Bodies["quality"],
      });
    case "rights":
      return api.PUT("/api/v1/clips/{clip_id}/rights", { ...path, body: body as Bodies["rights"] });
    case "approve":
      return api.PUT("/api/v1/clips/{clip_id}/approve", {
        ...path,
        body: body as Bodies["approve"],
      });
    default:
      return api.PUT("/api/v1/clips/{clip_id}/review", { ...path, body: body as Bodies["review"] });
  }
}

/** Save one part of a clip's review. The answer is the updated clip, which replaces the cached
 * one; the queue and the dashboard numbers are refreshed. */
export function useClipEdit<K extends keyof Bodies>(part: K, clipId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Bodies[K]) => unwrap<ClipDetail>(put(part, clipId, body)),
    onSuccess: (clip) => {
      qc.setQueriesData<ClipDetail>({ queryKey: ["clip", clipId] }, (old) =>
        old ? { ...clip, prev_id: old.prev_id, next_id: old.next_id } : clip,
      );
      void qc.invalidateQueries({ queryKey: ["clips"] });
      void qc.invalidateQueries({ queryKey: ["stats"] });
    },
  });
}

/** Rights for the whole recording: every clip cut from the clip's recording gets them. */
export function useRecordingRights(clipId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["RecordingRightsEdit"]) =>
      unwrap(
        api.PUT("/api/v1/clips/{clip_id}/recording-rights", {
          params: { path: { clip_id: clipId } },
          body,
        }),
      ),
    onSuccess: (result) => {
      qc.setQueriesData<ClipDetail>({ queryKey: ["clip", clipId] }, (old) =>
        old ? { ...result.clip, prev_id: old.prev_id, next_id: old.next_id } : result.clip,
      );
      // the other clips of the recording changed too
      void qc.invalidateQueries({ queryKey: ["clip"] });
      void qc.invalidateQueries({ queryKey: ["clips"] });
      void qc.invalidateQueries({ queryKey: ["stats"] });
    },
  });
}

export type MomentsPage = Schemas["MomentsPage"];
export type AudioMapData = Schemas["AudioMap"];

/** What is in an analysed recording (or in start..end of it), bin by bin, for the audio map. */
export function useAudioMap(sourceId: number, view?: { start: number; end: number }) {
  return useQuery({
    queryKey: ["audio-map", sourceId, view ?? null],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/sources/{source_id}/audio-map", {
          params: {
            path: { source_id: sourceId },
            query: view ? { start_s: view.start, end_s: view.end } : {},
          },
        }),
      ),
    placeholderData: keepPreviousData,
    staleTime: 5 * 60_000,
  });
}
export type Moment = Schemas["MomentOut"];
export type Run = Schemas["RunOut"];
export type MomentDecision = Schemas["DecisionEdit"]["decision"];

const busy = (runs: Run[] | undefined) =>
  runs?.some((r) => r.status === "queued" || r.status === "running") ?? false;

/** A recording's candidate moments; polled every 2 s while a scan or build is queued or running. */
export function useMoments(sourceId: number) {
  return useQuery({
    queryKey: ["moments", sourceId],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/sources/{source_id}/moments", {
          params: { path: { source_id: sourceId } },
        }),
      ),
    refetchInterval: (q) => (busy(q.state.data?.runs) ? 2000 : false),
  });
}

/** Answer a moment. The page updates at once; a failed save puts the old answer back. */
export function useDecide(sourceId: number) {
  const qc = useQueryClient();
  const key = ["moments", sourceId];
  return useMutation({
    mutationFn: ({ id, decision }: { id: number; decision: MomentDecision }) =>
      unwrap(
        api.PUT("/api/v1/moments/{moment_id}", {
          params: { path: { moment_id: id } },
          body: { decision },
        }),
      ),
    onMutate: async ({ id, decision }) => {
      await qc.cancelQueries({ queryKey: key });
      const before = qc.getQueryData<MomentsPage>(key);
      if (before)
        qc.setQueryData<MomentsPage>(key, {
          ...before,
          moments: before.moments.map((m) => (m.id === id ? { ...m, decision } : m)),
        });
      return { before };
    },
    onError: (_e, _v, ctx) => {
      if (ctx?.before) qc.setQueryData(key, ctx.before);
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: key }),
  });
}

/** Queue a scan, a build or a speaker split of a recording. */
export function useStartJob(sourceId: number, kind: "analyse" | "scan" | "build" | "split") {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => {
      const params = { params: { path: { source_id: sourceId } } };
      return unwrap(
        kind === "analyse"
          ? api.POST("/api/v1/sources/{source_id}/analyse", params)
          : kind === "scan"
            ? api.POST("/api/v1/sources/{source_id}/scan", params)
            : kind === "split"
              ? api.POST("/api/v1/sources/{source_id}/split", params)
              : api.POST("/api/v1/sources/{source_id}/build", params),
      );
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: ["moments", sourceId] }),
  });
}

/** Cancel a queued or running job, or start a failed one again. */
export function useJobAction(sourceId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ runId, action }: { runId: number; action: "cancel" | "retry" }) => {
      const params = { params: { path: { run_id: runId } } };
      return unwrap(
        action === "cancel"
          ? api.POST("/api/v1/runs/{run_id}/cancel", params)
          : api.POST("/api/v1/runs/{run_id}/retry", params),
      );
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["moments", sourceId] });
      void qc.invalidateQueries({ queryKey: ["runs"] });
      void qc.invalidateQueries({ queryKey: ["sources"] });
      void qc.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });
}

export type ExportsPage = Schemas["ExportsPage"];
export type ExportScope = Schemas["ExportCreate"]["scope"];

/** Store an upload; scanning is a separate explicit action. */
export function useUpload() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({
      file,
      onProgress,
      ...details
    }: {
      file: File;
      onProgress?: (percent: number | null) => void;
      permission: boolean;
      youtube_video_id?: string;
      evidence_ref?: string;
      speaker_ids?: number[];
      speaker_names?: string[];
    }) => {
      // a recording already in the library is recognised before it is sent, not after
      const sha256 = await fileSha256(file);
      if (sha256) {
        const known = await unwrap(api.POST("/api/v1/sources/check", { body: { sha256 } }));
        if (known.source)
          throw new Error(
            `This audio has already been uploaded (recording #${known.source.id}, ${known.source.file_name})`,
          );
      }
      let form: FormData;
      return unwrap(
        api.POST("/api/v1/sources", {
          fetch: onProgress
            ? (request) => uploadWithProgress(request, form, onProgress)
            : undefined,
          // the generated type says string; the form carries the File itself
          body: { file: file as unknown as string, ...details },
          bodySerializer: (b) => {
            form = new FormData();
            form.append("file", b.file as unknown as File);
            form.append("permission", String(b.permission ?? false));
            if (b.youtube_video_id) form.append("youtube_video_id", b.youtube_video_id);
            if (b.evidence_ref) form.append("evidence_ref", b.evidence_ref);
            for (const id of b.speaker_ids ?? []) form.append("speaker_ids", String(id));
            for (const name of b.speaker_names ?? []) form.append("speaker_names", name);
            return form;
          },
        }),
      );
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["sources"] });
      void qc.invalidateQueries({ queryKey: ["stats"] });
      void qc.invalidateQueries({ queryKey: ["speakers"] });
    },
  });
}

/** Exports so far, and how many clips each scope would export now. */
export function useYouTubeImport() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["YouTubeImport"]) =>
      unwrap(api.POST("/api/v1/sources/youtube", { body })),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["sources"] });
      void qc.invalidateQueries({ queryKey: ["stats"] });
    },
  });
}

/** Part of the project to export: one recording and/or one speaker (undefined = all). */
export type ExportOnly = { source_id?: number | undefined; speaker_id?: number | undefined };

export function useExports(only: ExportOnly = {}) {
  return useQuery({
    queryKey: ["exports", only],
    queryFn: () => unwrap(api.GET("/api/v1/exports", { params: { query: only } })),
    placeholderData: keepPreviousData,
  });
}

/** Write a dataset package and its ZIP. */
export function useCreateExport() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ scope, ...only }: { scope: ExportScope } & ExportOnly) =>
      unwrap(api.POST("/api/v1/exports", { body: { scope, ...only } })),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["exports"] }),
  });
}

/** Put an export's package in the bucket unpacked, for a training job to read. */
export function usePublishExport() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      unwrap(
        api.POST("/api/v1/exports/{export_id}/bucket", { params: { path: { export_id: id } } }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["exports"] }),
  });
}

/** Rights for a whole recording: saved on it and copied to all its clips. */
export function useSourceRights() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: { id: number } & Schemas["SourceRightsEdit"]) =>
      unwrap(
        api.PUT("/api/v1/sources/{source_id}/rights", {
          params: { path: { source_id: id } },
          body,
        }),
      ),
    onSuccess: () => {
      for (const key of ["sources", "clip", "clips", "stats", "exports"])
        void qc.invalidateQueries({ queryKey: [key] });
    },
  });
}

export function useSourceSpeakers() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ sourceId, ...body }: { sourceId: number } & Schemas["SourceSpeakersEdit"]) =>
      unwrap(
        api.PUT("/api/v1/sources/{source_id}/speakers", {
          params: { path: { source_id: sourceId } },
          body,
        }),
      ),
    onSuccess: () => {
      for (const key of ["sources", "speakers", "moments"])
        void qc.invalidateQueries({ queryKey: [key] });
    },
  });
}

export function useCreateSpeaker() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["SpeakerCreate"]) => unwrap(api.POST("/api/v1/speakers", { body })),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["speakers"] });
    },
  });
}

export function useSpeakers() {
  return useQuery({
    queryKey: ["speakers"],
    queryFn: () => unwrap(api.GET("/api/v1/speakers")),
  });
}

function invalidateSpeakers(qc: ReturnType<typeof useQueryClient>) {
  for (const key of ["speakers", "clips", "clip", "stats", "exports"])
    void qc.invalidateQueries({ queryKey: [key] });
}

export function useRenameSpeaker() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, name }: { id: number; name: string }) =>
      unwrap(
        api.PATCH("/api/v1/speakers/{speaker_id}", {
          params: { path: { speaker_id: id } },
          body: { name },
        }),
      ),
    onSuccess: () => invalidateSpeakers(qc),
  });
}

export function useMergeSpeaker() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, intoId }: { id: number; intoId: number }) =>
      unwrap(
        api.POST("/api/v1/speakers/{speaker_id}/merge", {
          params: { path: { speaker_id: id } },
          body: { into_id: intoId },
        }),
      ),
    onSuccess: () => invalidateSpeakers(qc),
  });
}

export function useProjectSettings() {
  return useQuery({
    queryKey: ["project-settings"],
    queryFn: () => unwrap(api.GET("/api/v1/project-settings")),
  });
}

/** Change the project's review rules; every clip's readiness is rechecked on the server. */
export function useSetProjectSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["ProjectSettingsEdit"]) =>
      unwrap(api.PUT("/api/v1/project-settings", { body })),
    onSuccess: () => {
      for (const key of ["project-settings", "clips", "clip", "stats", "exports", "speakers"])
        void qc.invalidateQueries({ queryKey: [key] });
    },
  });
}

export function useCreateRemoteBatch() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (job_ids: string[]) =>
      unwrap(api.POST("/api/v1/remote-jobs/batches", { body: { job_ids } })),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["remote-jobs"] });
      void qc.invalidateQueries({ queryKey: ["remote-recordings"] });
    },
  });
}

export type TrainingJob = Schemas["TrainingJobOut"];
export type TrainingCheckpoint = Schemas["CheckpointOut"];
export function useTrainingRecordings(projectId: number) {
  return useQuery({
    queryKey: ["training-recordings", projectId],
    enabled: projectId > 0,
    refetchInterval: 10000,
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/training/recordings", { params: { query: { project_id: projectId } } }),
      ),
  });
}
export function useTrainingJobs(projectId: number) {
  return useQuery({
    queryKey: ["training-jobs", projectId],
    enabled: projectId > 0,
    refetchInterval: 5000,
    queryFn: () =>
      unwrap(api.GET("/api/v1/training/jobs", { params: { query: { project_id: projectId } } })),
  });
}
export function useTrainingCheckpoints(projectId: number) {
  return useQuery({
    queryKey: ["training-checkpoints", projectId],
    enabled: projectId > 0,
    refetchInterval: 10000,
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/training/checkpoints", { params: { query: { project_id: projectId } } }),
      ),
  });
}
export function useTrainingCapabilities() {
  return useQuery({
    queryKey: ["training-capabilities"],
    queryFn: () => unwrap(api.GET("/api/v1/training/capabilities")),
  });
}
export function usePrepareTraining() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["TrainingPrepare"]) =>
      unwrap(api.POST("/api/v1/training/jobs", { body })),
    onSuccess: () => client.invalidateQueries({ queryKey: ["training-jobs"] }),
  });
}
export function useTrainingAction() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, action }: { id: string; action: "start" | "cancel" | "resume" }) =>
      unwrap(
        api.POST("/api/v1/training/jobs/{job_id}/{action}", {
          params: { path: { job_id: id, action } },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["training-jobs"] }),
  });
}
export function useEvaluateCheckpoints() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["EvaluationCreate"]) =>
      unwrap(api.POST("/api/v1/training/evaluations", { body })),
    onSuccess: () => client.invalidateQueries({ queryKey: ["training-jobs"] }),
  });
}

export type SourceRuns = Schemas["SourceRuns"];
export type ProcessJob = Schemas["ProcessRequest"]["job"];
export type Where = Schemas["ProcessRequest"]["where"];

/** The jobs of some recordings, newest first, with step times and a timestamped log; polled
 * every 2 s while any is waiting or running. */
export function useRuns(sourceIds: number[], limit = 10) {
  const ids = [...new Set(sourceIds)].sort((a, b) => a - b);
  return useQuery({
    queryKey: ["runs", ids, limit],
    enabled: ids.length > 0,
    placeholderData: keepPreviousData,
    queryFn: () => unwrap(api.GET("/api/v1/runs", { params: { query: { source: ids, limit } } })),
    refetchInterval: (q) => (q.state.data?.some((x) => busy(x.runs)) ? 2000 : false),
  });
}

/** Queue the same job for many recordings; each result says if it was queued or why not. */
export function useProcessMany() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { source_ids: number[]; job: ProcessJob; where: Where }) =>
      unwrap(api.POST("/api/v1/sources/process", { body })),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["sources"] });
      void qc.invalidateQueries({ queryKey: ["runs"] });
      void qc.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });
}
