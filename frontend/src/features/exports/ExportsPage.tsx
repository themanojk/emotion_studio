import {
  CloudUploadIcon,
  CopyIcon,
  DownloadIcon,
  ExternalLinkIcon,
  PackageIcon,
} from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { exportDownloadUrl } from "@/api/client";
import {
  useCreateExport,
  useExports,
  usePublishExport,
  useSources,
  useSpeakers,
  type ExportOnly,
  type Schemas,
  type ExportScope,
} from "@/api/hooks";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { QueryState } from "@/components/QueryState";
import { SaveButton } from "@/components/SaveButton";
import { TableSkeleton } from "@/components/TableSkeleton";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  stickyEnd,
} from "@/components/ui/table";

import { Blocking } from "@/components/Blocking";

import { AutoApproveSetting } from "./AutoApproveSetting";
import { SecondListenerSetting } from "./SecondListenerSetting";

const SCOPES: { value: ExportScope; name: string; about: string }[] = [
  {
    value: "eligible",
    name: "Training-ready",
    about:
      "fully reviewed: approved, rights approved, checks passed (and the second listener, if required)",
  },
  { value: "approved", name: "Approved", about: "every approved clip, even with steps still open" },
  { value: "all", name: "All clips", about: "every current clip, reviewed or not (for checking)" },
];

/** Datasets out: write the package (the reference-package format) and download it as a ZIP. */
export function ExportsPage() {
  const [only, setOnly] = useState<ExportOnly>({});
  const { data, isPending, error } = useExports(only);
  const { data: sources } = useSources();
  const { data: speakers } = useSpeakers();
  const create = useCreateExport();
  const [scope, setScope] = useState<ExportScope>("eligible");
  const count = data?.counts[scope] ?? 0;
  const chosen = SCOPES.find((s) => s.value === scope);
  const recordingName = (id?: number | null) => sources?.find((s) => s.id === id)?.file_name;
  const speakerName = (id?: number | null) => {
    const sp = speakers?.find((s) => s.id === id);
    return sp ? (sp.name ?? sp.key) : undefined;
  };
  const pick = (key: keyof ExportOnly, value: string) =>
    setOnly((o) => ({ ...o, [key]: value ? Number(value) : undefined }));

  function run() {
    create.mutate(
      { scope, ...only },
      {
        onSuccess: (e) => {
          toast.success(`Exported ${e.clip_count} clip${e.clip_count === 1 ? "" : "s"}`);
          window.location.assign(exportDownloadUrl(e.id));
        },
        onError: (e) => toast.error(`Not exported: ${e.message}`),
      },
    );
  }

  return (
    <section aria-labelledby="exports-title" className="space-y-6">
      <PageHeader
        id="exports-title"
        title="Exports"
        description="The dataset package: manifest.jsonl, one annotation per clip, 24 kHz WAV and archive FLAC audio, the field contract and collection rules, and an index.html to listen and check. Same layout as the reference package."
      />
      <Card>
        <CardHeader>
          <CardTitle>New export</CardTitle>
          <CardDescription>
            Writes the package into data/exports/ and downloads its ZIP.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-wrap items-end gap-4">
          <div className="grid gap-1.5">
            <Label htmlFor="export-scope">Clips</Label>
            <NativeSelect
              id="export-scope"
              value={scope}
              onChange={(e) => setScope(e.target.value as ExportScope)}
            >
              {SCOPES.map((s) => (
                <NativeSelectOption key={s.value} value={s.value}>
                  {s.name} ({data?.counts[s.value] ?? "…"})
                </NativeSelectOption>
              ))}
            </NativeSelect>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="export-recording">Recording</Label>
            <NativeSelect
              id="export-recording"
              value={only.source_id ?? ""}
              onChange={(e) => pick("source_id", e.target.value)}
            >
              <NativeSelectOption value="">All recordings</NativeSelectOption>
              {sources?.map((s) => (
                <NativeSelectOption key={s.id} value={s.id}>
                  {s.file_name}
                </NativeSelectOption>
              ))}
            </NativeSelect>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="export-speaker">Speaker</Label>
            <NativeSelect
              id="export-speaker"
              value={only.speaker_id ?? ""}
              onChange={(e) => pick("speaker_id", e.target.value)}
            >
              <NativeSelectOption value="">All speakers</NativeSelectOption>
              {speakers?.map((s) => (
                <NativeSelectOption key={s.id} value={s.id}>
                  {s.name ?? s.key}
                </NativeSelectOption>
              ))}
            </NativeSelect>
          </div>
          <SaveButton saving={create.isPending} disabled={count === 0} onClick={run}>
            <PackageIcon aria-hidden /> Export {count} clip{count === 1 ? "" : "s"} and download
          </SaveButton>
          <p className="basis-full text-sm text-muted-foreground">
            {chosen?.name}: {chosen?.about}.
          </p>
          {data && <Blocking blocking={data.blocking} />}
          <div className="basis-full space-y-2">
            <SecondListenerSetting />
            <AutoApproveSetting />
          </div>
        </CardContent>
      </Card>
      <Card className="py-0">
        <QueryState isPending={isPending} error={error} skeleton={<TableSkeleton rows={3} />}>
          {data?.exports.length === 0 ? (
            <EmptyState icon={PackageIcon} title="No exports yet">
              Your exports are listed here to download again.
            </EmptyState>
          ) : (
            <Table aria-label="Exports, newest first">
              <TableHeader>
                <TableRow className="bg-muted/40 hover:bg-muted/40">
                  <TableHead className="pl-4">Created</TableHead>
                  <TableHead>Clips</TableHead>
                  <TableHead>Minutes</TableHead>
                  <TableHead>Scope</TableHead>
                  <TableHead>Only</TableHead>
                  <TableHead>Package</TableHead>
                  <TableHead className={`pr-4 text-right ${stickyEnd}`}>
                    <span className="sr-only">Training data</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data?.exports.map((e) => (
                  <TableRow key={e.id}>
                    <TableCell className="pl-4">
                      {new Date(e.created_at).toLocaleString()}
                    </TableCell>
                    <TableCell className="tabular-nums">{e.clip_count}</TableCell>
                    <TableCell className="tabular-nums">{e.minutes.toFixed(1)}</TableCell>
                    <TableCell>
                      {SCOPES.find((s) => s.value === e.scope)?.name ?? e.scope}
                    </TableCell>
                    <TableCell>
                      <OnlyCell
                        text={
                          [recordingName(e.source_id), speakerName(e.speaker_id)]
                            .filter(Boolean)
                            .join(" · ") || "—"
                        }
                      />
                    </TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">
                      <span className="block max-w-56 truncate" title={e.name}>
                        {e.name}
                      </span>
                    </TableCell>
                    <TableCell className={`pr-4 ${stickyEnd}`}>
                      <div className="flex items-center justify-end gap-1">
                        <BucketCell exp={e} />
                        <Button asChild size="sm" variant="outline">
                          <a href={exportDownloadUrl(e.id)} download>
                            <DownloadIcon aria-hidden /> ZIP
                          </a>
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </QueryState>
      </Card>
    </section>
  );
}

/** Where a training job can read the package: its unpacked folder in the bucket (gs://...),
 * to copy, and the Cloud console page. Older exports can be put there on request. */
function BucketCell({ exp }: { exp: Schemas["ExportOut"] }) {
  const publish = usePublishExport();
  if (exp.gcs_folder) {
    const folder = exp.gcs_folder;
    return (
      <div className="flex items-center gap-1">
        <Button
          size="sm"
          variant="outline"
          title={folder}
          onClick={() =>
            void navigator.clipboard
              .writeText(folder)
              .then(() => toast.success("Bucket path copied: give it to the training job"))
              .catch(() => toast.error(`Could not copy; the path is ${folder}`))
          }
        >
          <CopyIcon aria-hidden /> Copy gs:// path
        </Button>
        {exp.console_url && (
          <Button asChild size="sm" variant="ghost" title="Open in the Google Cloud console">
            <a href={exp.console_url} target="_blank" rel="noreferrer">
              <ExternalLinkIcon aria-hidden />
              <span className="sr-only">Open in the Google Cloud console</span>
            </a>
          </Button>
        )}
      </div>
    );
  }
  if (!exp.gcs_zip) return null;
  return (
    <SaveButton
      size="sm"
      variant="outline"
      saving={publish.isPending}
      onClick={() =>
        publish.mutate(exp.id, {
          onSuccess: () => toast.success("The package is in the bucket"),
          onError: (err) => toast.error(err.message),
        })
      }
    >
      <CloudUploadIcon aria-hidden /> Put in bucket
    </SaveButton>
  );
}

function OnlyCell({ text }: { text: string }) {
  return (
    <span className="block max-w-64 truncate" title={text}>
      {text}
    </span>
  );
}
