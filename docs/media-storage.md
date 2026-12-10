# Private media storage and authorized ingestion

The API, CLI and workers use Application Default Credentials (ADC). Production media storage
is `gcs`, bucket `voice-emotion`; `local` is an explicit offline/test mode. API and worker
processes must receive the same configuration and ADC identity. No credential files or signed
URLs are stored in the database. `.env` is not committed. The Google ADC loader reads standard
process environment variables. The Makefile loads the root `.env` into native API, CLI and worker
processes through `uv --env-file`. For direct commands outside Make, export
`GOOGLE_APPLICATION_CREDENTIALS` or pass the same `--env-file` explicitly.

## Credentials and bucket setup

1. Install the Google Cloud CLI and FFmpeg (`ffmpeg` and `ffprobe`). Run `uv sync` in `backend`
   for the Google Cloud Storage client and yt-dlp. The lockfile records tested versions.
2. Select a project and create/use a dedicated media service account. On **this bucket only**,
   grant the runtime account `roles/storage.objectCreator` and `roles/storage.objectViewer`.
   The signer account needs object read access. This app never requires object deletion.
3. Enable the IAM Service Account Credentials API in the signer's project. Grant the caller
   `roles/iam.serviceAccountTokenCreator` on the signer account (includes `signBlob`). For an
   attached service account signing as itself, grant that permission to itself on that account.
4. Prefer local impersonated ADC (no downloaded private key):

   ```sh
   gcloud auth application-default login --impersonate-service-account=SERVICE_ACCOUNT_EMAIL
   ```

   Alternatively use ordinary `gcloud auth application-default login` and set
   `EMOTION_CLIPS_GCS_SIGNER_EMAIL=SERVICE_ACCOUNT_EMAIL` for IAM signing. Merely running
   `gcloud auth login` is not ADC. On GCP use an attached workload identity; configure the
   signer email for credentials that cannot sign directly. Set `EMOTION_CLIPS_GCS_PROJECT`
   when ADC cannot discover the project. A JSON key is not needed.
5. Keep `voice-emotion` private: enable uniform bucket-level access and public access prevention,
   and remove any existing `allUsers` / `allAuthenticatedUsers` grants. The app never creates
   public ACLs or changes bucket IAM. An administrator must verify these bucket settings.
6. Configure GCS CORS for the exact frontend origins to let wavesurfer fetch redirected audio:

   ```json
   [{"origin":["http://127.0.0.1:5173","http://localhost:5173"],
     "method":["GET","HEAD"],
     "responseHeader":["Content-Type","Content-Length","Content-Range","Accept-Ranges"],
     "maxAgeSeconds":3600}]
   ```

   Apply with `gcloud storage buckets update gs://voice-emotion --cors-file=cors.json` after
   reviewing the origins for your deployment. CORS grants no object access by itself.

Google references: [ADC authentication](https://docs.cloud.google.com/storage/docs/authentication),
[V4 signing and permissions](https://docs.cloud.google.com/storage/docs/access-control/signing-urls-with-helpers).

## Existing local service-account JSON

Store the JSON key at `.secrets/gcs-service-account.json` (ignored by Git), with directory
permissions `700` and file permissions `600`. Set `GOOGLE_APPLICATION_CREDENTIALS` in the root
`.env` to its absolute path, and set `EMOTION_CLIPS_GCS_PROJECT` to the service-account project.
Keep `EMOTION_CLIPS_GCS_BUCKET=voice-emotion`. The bucket can belong to a different project.
Leave `EMOTION_CLIPS_GCS_SIGNER_EMAIL` unset for private-key credentials: they sign locally and
do not need IAM signBlob permission. Object create and read permissions on the bucket are
still required. Restart both `make api` and `make worker` after changing credentials.
Never commit or share the JSON contents.

## Import and playback

The Library has a YouTube import form. `POST /api/v1/sources/youtube` accepts:

```json
{"url":"https://www.youtube.com/watch?v=VIDEO_ID", "permission":true,
 "evidence_ref":"licence-or-consent-record-reference"}
```

The API accepts one exact 11-character video ID, watch, short link, shorts, live or embed URL.
Tracking, playlists attached to a video and playback offsets do not change identity. A playlist
without a video is rejected. Downloads always use the canonical watch URL, ignore local yt-dlp
configuration, and do not supply cookies or bypass restrictions. Only import media you are
permitted to download and use for TTS training. Authorization is an explicit human attestation;
the app does not determine legal rights from the URL.

Local uploads require `permission=true`. For audio already extracted from YouTube, send the
original `youtube_video_id` (ID or URL) and `evidence_ref` with the file. The upload form records the uploader's standing confirmation of existing permission, without a repeated checkbox. This is an
attestation, not independent licence verification. The upload form defaults
to this mode and accepts one recording per video. The canonical ID is checked under the project
lock before processing the audio. Repeated video IDs or identical decoded audio return HTTP 409
without replacing existing assets or queuing another scan. Lossy re-encodings may change the
decoded hash, so retain the original video ID during conversion. URL-based imports still reuse
existing sources. General authorized uploads may omit the video ID.

The Upload recordings button opens a popup where you select the file and fill in its details,
then explicitly press Upload. Optionally send repeated multipart `speaker_ids` for existing
active speakers in the project, and/or `speaker_names` to create/reuse named participants.
The popup supports selecting multiple existing speakers and comma-separated new names.
Participants are saved against the source. A single declared speaker becomes the proposed
voice for new clips; with multiple participants, diarization continues to propose each clip's
speaker. Tags do not automatically map or confirm individual clip identities. Existing reviewed
clips remain unchanged, and new clips still need speaker review.

All newly stored GCS media uses the `system_upload/` prefix, configurable with
`EMOTION_CLIPS_GCS_PREFIX`, followed by tenant/project paths. Original uploads preserve the sanitized filename with the
SHA-256 appended before the extension (`recording-<sha256>.mp3`). The library retains the original
display name. Existing
objects remain at their recorded locations and keep working; nothing is moved or deleted.

 CLI ingestion uses
`emotion-clips sources add FILE --permission --evidence-ref RECORD`; standalone builds also
require `--permission`. Stored rejected or expired rights are never silently approved by duplicate
imports, and workers recheck source rights before processing. The legacy Flask UI/prototype is
not the supported ingestion path; use the API/CLI for private GCS ingestion.

Source, derived WAV, archive FLAC, context snippets and newly created export ZIPs are private
immutable GCS objects. DB paths contain `gs://` references. Local files are processing caches;
missing or corrupt GCS caches are rehydrated atomically and SHA-256 checked. Existing local
paths remain readable. The audio routes tenant-check the record and issue a fresh 307 redirect
to a V4 GET signed URL (15 minutes by default, configurable up to one hour). Redirects are
`no-store`; GCS handles Range requests. Reopen the API audio URL after expiry to renew it.
Treat signed URLs as bearer credentials and do not log/share them.

The app still has its original **no-login development tenancy model**. Tenant checks prevent
accidental cross-tenant lookups but the caller can choose the tenant; this is not user
authentication. Keep the API on loopback/trusted access until proper login is implemented.

## Identity, reuse and concurrency

- Deduplication scope is a project within a tenant. Separate projects keep their review state.
- A transaction locks the project before checking `source_videos(project_id, video_id)`
  and before any YouTube download. Concurrent imports wait for the first transaction to finish;
  a successful duplicate returns the source without another download or scan. Source sequence
  allocation and clip registration also use a project database lock. SQLite and PostgreSQL are
  supported; PostgreSQL is the production database. Downloads currently run synchronously and
  hold this lock, so imports in a project serialize. Tenant locks are used only when creating a new project. For higher volume, use a worker-backed claim
  queue with leases; do not remove the lock without replacing that protection.
- A failed transaction rolls back its claim. Retry is safe. An immutable object uploaded before
  a DB failure may remain unreferenced; retries reuse it. There is no automatic garbage collection
  or deletion that could remove another transaction's media. The queue is notified only after
  the source/run transaction commits. A crash between commit and enqueue still needs manual
  rescan/recovery; a transactional queue outbox is a separate improvement.
- `Source.sha256` remains the original container's byte hash. `normalized_sha256` hashes a
  versioned `decoded-f32le-native-v1` header (rate, channel count/layout) and the decoded PCM
  stream. This strips container/metadata differences while preserving channels, native sample
  rate, timing and full decoded precision. It does not alter gain, trim silence, downmix, or
  downsample. Normalized hash and canonical YouTube identity have DB unique constraints.
- Identical decoded audio under another video ID points to the same source and clips. Every
  origin keeps its own video ID, authorizer and evidence reference in `source_videos`.
  The first source's video ID remains canonical. A new ID requires one download to inspect it.
- YouTube clip IDs are `youtube-{video_id}-{start_ms}-{end_ms}`; the actual cut uses these same
  millisecond bounds. Labels are metadata. Existing non-YouTube and imported clip IDs are not
  rewritten. The unique `(source_id, uid)` constraint and project lock protect simultaneous
  builds; repeat builds reuse audio and human reviews.
- Overlap is not exact equality. Shifted intervals are preserved, and a later build no longer
  deletes clips just because they disappeared from its output. Review overlapping clips before
  using them in a training dataset. Split by source/duplicate group (and speaker where applicable),
  not randomly by clip. Cross-project/perceptual split leakage is not automatically resolved.

Objects use tenant/project prefixes and full byte SHA-256 keys. Clips additionally include the
video ID and millisecond interval in their prefix. `if_generation_match=0` makes creation atomic;
a pre-existing object must have matching SHA-256 metadata and size before reuse. No overwrite,
public ACL, or deletion is attempted.

## Existing assets and rollout

Back up the database and apply the new Alembic migration with `emotion-clips db upgrade` before
starting the updated API/worker. Stop old workers during rollout. The migration adds nullable
identity columns and an origin table; it does not read audio, call Google or rewrite reviews.

Inspect existing assets without uploads:

```sh
uv run python -m emotion_clips.services.media_backfill --tenant littra
```

Then, after ADC is configured, publish approved, unexpired sources and their existing clips:

```sh
uv run python -m emotion_clips.services.media_backfill --tenant littra --apply
```

This is idempotent and leaves local files intact. Missing files and unapproved sources are
reported. Existing duplicate source rows with reviews are **reported, not merged/deleted**;
only one gets the unique normalized identity. Backfill before importing new URLs to reuse old
container variants. Existing records have no YouTube URL provenance, so their video IDs cannot
be safely inferred from arbitrary filenames. They retain their existing clip IDs. An authorized
YouTube import that exactly matches their decoded audio adds its origin alias without rewriting
historical IDs; new intervals use the first attached video ID. Existing export ZIPs remain local; new exports use GCS.

## Chromaprint evaluation

Chromaprint is designed for near-identical **music recordings**, not general-purpose speech or
short-laughter matching ([upstream design notes](https://github.com/acoustid/chromaprint)). Exact
fingerprint string equality is not a reliable duplicate policy. Lossy re-encodes, gain changes,
trimming, different sample rates and partial dialogue reuse are intentionally not merged by
our exact normalized hash.

Do not enable automatic Chromaprint deduplication/deletion. A suitable next experiment is an
optional `fpcalc` job on longer recordings, comparing raw fingerprints using offset alignment
and Hamming distance over a substantial overlap, with duration/low-information checks. Store
ranked candidates and scores for a person to listen to; preserve both sources, provenance and
rights until reviewed. Calibrate thresholds on a labeled Hindi dialogue/laughter set including
silence, music and unrelated same-speaker speech. No validated threshold or labeled set exists
in this repository, so perceptual matching is deliberately not an ingestion gate. No audio is
sent to the public AcoustID service.

## Verification and deployment blockers

Use Node 24 for the frontend checks (the installed Node 22.13 runtime lacks the zstd API used
by the current test dependencies). Tests use synthesized audio, a GCS test double and mocked YouTube downloads; they do not ingest
real YouTube media. Run `make check`; for real database locking tests set
`EMOTION_CLIPS_TEST_PG` to an empty throwaway PostgreSQL database (never production).

On the implementation machine ADC was absent, so live bucket privacy/IAM, CORS, upload, cache
download and signed playback must be verified after credentials are supplied. No existing
production database was migrated or private media uploaded as part of implementation. Test an
explicitly authorized short recording after setup; verify import twice gives one source, GCS
objects cannot be fetched without a signature, and signed playback supports seeking and expires.

### Deployed revision 0006 compatibility

During startup repair, the configured database was found at revision `0006`, with
`projects.auto_approve BOOLEAN NOT NULL DEFAULT false`. Neither the checkout nor origin/main
contained its migration. The compatibility definition and merge revision `f91a0006merge`
allow both the deployed branch and the private-media branch to upgrade normally. Existing
`auto_approve` values are retained; no automatic review approval behavior is enabled. Do not
stamp the database back to 0005 or delete its setting to make an upgrade proceed.

### Deployed spot-check revision

The live database later reported revision `0007`, absent from local and remote history. Schema
comparison found only the additional `clips.spot_check BOOLEAN NOT NULL DEFAULT false` column
beyond the existing media schema. The compatibility definition preserves that flag and merges
with speaker participants at `f720merge`. It neither resets data nor activates automatic review.

### Upload progress and playback

File uploads show measured browser-to-API byte progress. At 100%, the popup switches to
“Checking audio and saving to cloud storage”; it closes only after the server confirms success.
This percentage does not claim to measure the subsequent GCS transfer or normalization.
Neither file upload nor URL import starts a scan. Choose Find laughs explicitly to process
a saved recording. Metadata uses ffprobe when libsndfile cannot recognize the audio container.
Each Library row offers a 30-second preview, generated on demand and privately stored;
previewing never launches analysis or changes review state.
