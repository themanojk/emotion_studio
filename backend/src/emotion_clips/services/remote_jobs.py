"""Postgres-backed coordinator, independent of either disposable processing pod."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import UserError
from ..core.media import digest_file
from ..core.remote_bootstrap import bootstrap_payload
from ..core.remote_contract import AnalysisOptions, JobSpec, canonical_gcs_uri
from ..core.remote_storage import RemoteStorage
from ..core.runpod import RunPod, RunPodError
from ..core.settings import get_settings
from ..db.models import Project, RemoteMediaJob, Tenant
from .remote_stages import validate_result

logger = logging.getLogger(__name__)

TERMINAL = {"draft", "completed", "failed", "cancelled", "batched"}


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def stage_root(spec: JobSpec, stage: str, details: dict[str, Any]) -> str:
    return f"{spec.output_uri}/{stage}/attempt-{details.get('attempt', 1)}"


def configuration_blockers() -> list[str]:
    """Return actionable missing configuration without disclosing credentials."""
    settings = get_settings()
    names = []
    required = ["runpod_api_key"]
    required += (
        ["runpod_bundle_uri", "runpod_bundle_sha256", "runpod_gcs_secret_name", "runpod_hf_secret_name"]
        if settings.runpod_bootstrap
        else ["runpod_gpu_template", "runpod_cpu_template"]
    )
    for name in required:
        if not getattr(settings, name):
            names.append(name.upper())
    if settings.runpod_cpu_cores & (settings.runpod_cpu_cores - 1):
        names.append("RUNPOD_CPU_CORES must be a power of two")
    return names


def get_job(s: Session, tenant: Tenant, job_id: str, *, lock: bool = False) -> RemoteMediaJob:
    statement = (
        select(RemoteMediaJob)
        .join(Project)
        .where(Project.tenant_id == tenant.id, RemoteMediaJob.id == job_id)
    )
    if lock:
        statement = statement.with_for_update(of=RemoteMediaJob)
    job = s.scalar(statement)
    if job is None:
        raise UserError("Remote job not found in this tenant")
    return job


def create_job(
    s: Session,
    tenant: Tenant,
    source_uri: str,
    project_id: int,
    authorized: bool,
    store: RemoteStorage | None = None,
    *,
    reprocess: bool = False,
    library: bool = False,
    num_speakers: int | None = None,
    device: str = "cuda",
) -> RemoteMediaJob:
    """Prepare a draft and pin source generation; creating a draft never provisions compute."""
    if not authorized:
        raise UserError("Only authorized media can be processed")
    project = s.scalar(
        select(Project).where(Project.id == project_id, Project.tenant_id == tenant.id).with_for_update()
    )
    if project is None:
        raise UserError("Project not found in this tenant")
    settings = get_settings()
    store = store or RemoteStorage()
    try:
        uri = canonical_gcs_uri(source_uri, settings.gcs_bucket)
    except ValueError as exc:
        raise UserError(str(exc)) from exc
    # only the shared recording folder: never another team's uploads or anyone's outputs. A
    # Library recording (library=True) was looked up in this team's own sources by the caller.
    folder = f"gs://{settings.gcs_bucket}/{settings.remote_recording_prefix.strip('/')}/"
    if library:
        if "/../" in uri:
            raise UserError("Not a recording path")
    elif not uri.startswith(folder) or "/../" in uri[len(folder) - 1 :]:
        raise UserError(f"Only recordings in {folder} can be processed remotely")
    try:
        source = store.pin(uri)
    except ValueError as exc:
        raise UserError(str(exc)) from exc
    options = AnalysisOptions(
        diarization_model=settings.remote_diarization_model,
        vosk_model=settings.remote_vosk_model,
        cpu_workers=min(settings.remote_cpu_workers, settings.runpod_cpu_cores),
        categories_sha256=digest_file(settings.categories_path),
        **({"num_speakers": num_speakers} if num_speakers else {}),
        **({"device": device} if device != "cuda" else {}),
    )
    key = hashlib.sha256(
        json.dumps({"source": source.model_dump(), "options": options.model_dump()}, sort_keys=True).encode()
    ).hexdigest()
    existing = s.scalar(
        select(RemoteMediaJob).where(
            RemoteMediaJob.project_id == project.id, RemoteMediaJob.request_key == key
        )
    )
    if existing and not reprocess:
        return existing
    if reprocess:
        key = hashlib.sha256((key + uuid.uuid4().hex).encode()).hexdigest()
    identity = uuid.uuid4().hex
    spec = JobSpec(
        job_id=identity,
        tenant_id=tenant.id,
        project_id=project.id,
        source=source,
        output_uri=f"gs://{settings.gcs_bucket}/{settings.remote_output_prefix.strip('/')}/"
        f"{tenant.id}/{project.id}/{identity}",
        authorized_media=True,
        options=options,
    )
    store.put_json(f"{spec.output_uri}/spec.json", spec.model_dump(mode="json"))
    job = RemoteMediaJob(
        id=identity,
        project_id=project.id,
        request_key=key,
        status="draft",
        spec=spec.model_dump(mode="json"),
        state={"stage": "gpu"},
        progress={},
    )
    s.add(job)
    s.flush()
    return job


def recording_catalog(s: Session, tenant: Tenant, project_id: int) -> list[dict[str, Any]]:
    """Attach tenant-scoped job status to recordings in the configured shared input folder."""
    project = s.scalar(select(Project).where(Project.id == project_id, Project.tenant_id == tenant.id))
    if project is None:
        raise UserError("Project not found in this tenant")
    jobs = s.scalars(
        select(RemoteMediaJob)
        .where(RemoteMediaJob.project_id == project_id)
        .order_by(RemoteMediaJob.created_at.desc())
    ).all()
    items = RemoteStorage().recordings()
    for item in items:
        matching = next(
            (
                job
                for job in jobs
                if not job.spec.get("recordings")
                and job.spec.get("source", {}).get("uri") == item["uri"]
                and job.spec.get("source", {}).get("generation") == item["generation"]
            ),
            None,
        )
        status = matching.status if matching else "new"
        if matching and status == "batched":
            if matching.state.get("batch_stage_done"):
                status = "analyzed" if matching.state.get("stage") == "gpu" else "finishing"
            else:
                status = "running" if matching.progress else "queued"
        item.update(
            status=status,
            job_id=matching.id if matching else None,
            output_uri=matching.spec["output_uri"] if matching else None,
            batch_parent=matching.state.get("batch_parent") if matching else None,
        )
    return items


def reprocess_job(s: Session, tenant: Tenant, identity: str) -> RemoteMediaJob:
    """Create a new draft and output folder while retaining completed results."""
    job = get_job(s, tenant, identity, lock=True)
    if job.status != "completed":
        raise UserError("Only completed recordings can be reprocessed; resume failed jobs instead")
    return create_job(s, tenant, job.spec["source"]["uri"], job.project_id, True, reprocess=True)


def create_batch(
    s: Session, tenant: Tenant, identities: list[str], store: RemoteStorage | None = None
) -> RemoteMediaJob:
    """Freeze selected recordings into one shared-pod batch without starting compute."""
    if not identities or len(identities) != len(set(identities)) or len(identities) > 50:
        raise UserError("Select between one and fifty distinct recordings")
    s.scalar(select(Tenant).where(Tenant.id == tenant.id).with_for_update())
    members = [get_job(s, tenant, identity, lock=True) for identity in identities]
    parents = {j.state.get("batch_parent") for j in members}
    if len(parents) == 1 and None not in parents:
        parent = get_job(s, tenant, str(next(iter(parents))), lock=True)
        if parent.status == "draft" and set(parent.state.get("members", [])) == set(identities):
            return parent
    if any(
        j.status not in {"draft", "failed", "cancelled"}
        or j.state.get("batch_parent")
        or j.spec.get("recordings")
        for j in members
    ):
        raise UserError("Select unprocessed recordings or prepare a new reprocess draft")
    if len({j.project_id for j in members}) != 1:
        raise UserError("Batch recordings must belong to the same project")
    for member in members:
        details = member.state.get(member.state.get("stage", "gpu"), {})
        if details.get("attempted_at") and not details.get("ended_at"):
            raise UserError("Reconcile existing compute before adding this recording to a batch")
    store = store or RemoteStorage()
    identity = uuid.uuid4().hex
    spec = JobSpec.model_validate(members[0].spec)
    spec.job_id = identity
    spec.output_uri = spec.output_uri.rsplit("/", 1)[0] + "/" + identity
    recordings = []
    for member in members:
        child = JobSpec.model_validate(member.spec)
        child.analysis_result_uri = (
            member.state.get("gpu", {}).get("result_uri", "")
            if member.state.get("gpu", {}).get("verified")
            else ""
        )
        recordings.append(child.model_dump(exclude={"recordings"}))
    from ..core.remote_contract import RecordingSpec

    spec.recordings = [RecordingSpec.model_validate(value) for value in recordings]
    store.put_json(spec.output_uri + "/spec.json", spec.model_dump(mode="json"))
    batch = RemoteMediaJob(
        id=identity,
        project_id=members[0].project_id,
        request_key=identity,
        status="draft",
        spec=spec.model_dump(mode="json"),
        state={"stage": "gpu", "members": identities},
        progress={},
    )
    if all(recording.analysis_result_uri for recording in spec.recordings):
        from ..core.remote_contract import StageResult

        entries = []
        for recording in spec.recordings:
            child = JobSpec.model_validate(recording.model_dump())
            saved = store.read_json(child.analysis_result_uri)
            if saved is None:
                raise UserError("A saved GPU result is missing; reconcile before preparing")
            validate_result(store, saved, child, "gpu")
            entries.append(
                {
                    "job_id": child.job_id,
                    "source_uri": child.source.uri,
                    "result_uri": child.analysis_result_uri,
                }
            )
        root = spec.output_uri + "/gpu/attempt-1"
        index = store.put_json(root + "/batch-index.json", {"recordings": entries})
        store.put_json(
            root + "/done.json",
            StageResult(job_id=identity, stage="gpu", artifacts=[index], elapsed_seconds=0).model_dump(
                mode="json"
            ),
        )
        batch.state = {
            "stage": "cpu",
            "members": identities,
            "gpu": {"attempt": 1, "verified": True, "result_uri": root + "/done.json", "ended_at": now_iso()},
        }
    s.add(batch)
    for member in members:
        member.state = {**member.state, "batch_parent": identity}
        member.status = "batched"
    s.flush()
    return batch


def sync_batch_members(
    s: Session, tenant: Tenant, batch: RemoteMediaJob, store: RemoteStorage | None = None
) -> None:
    """Expose per-recording checkpoints while shared compute belongs only to its parent."""
    store = store or RemoteStorage()
    saved_results: dict[str, dict[str, str]] = {}
    for kind in ("gpu", "cpu"):
        details = batch.state.get(kind, {})
        if details.get("verified") and details.get("result_uri"):
            index = store.read_json(details["result_uri"].removesuffix("done.json") + "batch-index.json")
            if index:
                saved_results[kind] = {entry["job_id"]: entry["result_uri"] for entry in index["recordings"]}
    completed = int(batch.progress.get("batch_completed", 0))
    for number, identity in enumerate(batch.state.get("members", [])):
        child = get_job(s, tenant, identity, lock=True)
        stage = batch.state.get("stage", "gpu")
        state = copy.deepcopy(child.state)
        if state.get("stage") != stage:
            child.progress = {}
        state["stage"] = stage
        if batch.progress.get("current_job_id") == identity:
            child.progress = {key: value for key, value in batch.progress.items() if key != "steps"}
        state["batch_stage_done"] = number < completed or identity in saved_results.get(stage, {})
        for kind, results in saved_results.items():
            if identity in results:
                state[kind] = {"result_uri": results[identity], "verified": True}
        child.state = state
        child.updated_at = datetime.now(UTC)
        if batch.status == "completed":
            child.status = "completed"
        elif batch.status in {"failed", "cancelled"}:
            child.status = "completed" if stage == "cpu" and state["batch_stage_done"] else batch.status
            child.error = None if child.status == "completed" else batch.error
        else:
            child.status = "batched"


def start_job(job: RemoteMediaJob) -> None:
    """Explicit paid-start boundary; preserve successful GPU results on a CPU retry."""
    if job.state.get("batch_parent"):
        raise UserError("Start or resume this recording from its shared batch")
    if job.status not in {"draft", "failed", "cancelled"}:
        raise UserError("This job is already running or complete")
    blockers = configuration_blockers()
    if blockers:
        raise UserError("Configure before starting: " + ", ".join(blockers))
    state = copy.deepcopy(job.state)
    stage = state.get("stage", "gpu")
    previous = state.get(stage, {})
    if previous.get("attempted_at") and not previous.get("ended_at"):
        raise UserError("Previous pod creation or cleanup is unresolved; reconcile it before retrying")
    if previous:
        state.setdefault("history", []).append({"stage": stage, **previous})
    state[stage] = {"attempt": previous.get("attempt", 0) + 1}
    state.pop("failure", None)
    state.pop("rejected_gpu_types", None)  # capacity changes: a new start may try every GPU again
    job.state, job.status, job.error = state, "queued", None
    job.progress = {}


def cancel_job(job: RemoteMediaJob) -> None:
    """Request cleanup; cancellation is complete only after owned compute is confirmed gone."""
    if job.state.get("batch_parent"):
        raise UserError("Stop this recording from its shared batch")
    if job.status in {"completed", "cancelled"}:
        return
    job.status = "cancelled" if job.status == "draft" else "cancelling"


def stage_args(spec: JobSpec, stage: str, details: dict[str, Any], state: dict[str, Any]) -> list[str]:
    """The worker's arguments for one recording's stage (on its own machine or a shared one)."""
    args = ["stage", "--spec", f"{spec.output_uri}/spec.json", "--stage", stage]
    args += ["--attempt", str(details["attempt"])]
    if stage == "cpu":
        args += ["--analysis-result", f"{stage_root(spec, 'gpu', state['gpu'])}/done.json"]
        if state.get("mode") == "split":  # a Library split: the same clip list a split here makes
            args.append("--split")
    return args


def pod_payload(spec: JobSpec, stage: str, details: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Use prepared templates for images/secrets; only non-secret job arguments travel here."""
    command = ["python", "-m", "emotion_clips.worker.remote", *stage_args(spec, stage, details, state)]
    progress = f"{stage_root(spec, stage, details)}/bootstrap.json"
    return machine_payload(
        command, stage, details["name"], progress, get_settings().remote_stage_timeout_seconds
    )


def machine_payload(
    command: list[str],
    stage: str,
    name: str,
    progress_uri: str,
    lifetime_seconds: int,
    *,
    analysis: bool = False,
) -> dict[str, Any]:
    """A pod running `command` (after installing the worker): RunPod removes it at `stopAt`.
    `analysis`: a CPU machine that also analyses (who speaks when, the sounds) on its cores."""
    settings = get_settings()
    deadline = datetime.now(UTC) + timedelta(seconds=lifetime_seconds)
    payload: dict[str, Any] = {
        "name": name,
        "templateId": settings.runpod_gpu_template if stage == "gpu" else settings.runpod_cpu_template,
        "entrypoint": command,
        "cmd": [],
        "ports": [],
        "stopAt": deadline.isoformat(),
        "restarts": {"policy": "NEVER", "terminateOnExit": False},
        "env": {
            "EMOTION_CLIPS_GCS_BUCKET": settings.gcs_bucket,
            "EMOTION_CLIPS_REMOTE_OUTPUT_PREFIX": settings.remote_output_prefix,
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
        },
    }
    if settings.gcs_project:
        payload["env"]["EMOTION_CLIPS_GCS_PROJECT"] = settings.gcs_project
    if settings.runpod_bootstrap:
        extras = ["remote-cpu", "remote-gpu"] if analysis else None
        boot = bootstrap_payload(command, stage, progress_uri, extras)
        payload.pop("templateId")
        payload["env"].update(boot.pop("env"))
        payload.update(boot)
    if analysis:
        payload["env"]["EMOTION_ANALYSIS_THREADS"] = str(settings.runpod_cpu_cores)
    if settings.runpod_data_centers:
        payload["dataCenterIds"] = settings.runpod_data_centers
    payload["gpu" if stage == "gpu" else "cpu"] = (
        {
            "id": settings.runpod_gpu_type,
            "count": 1,
            "minCudaVersion": settings.runpod_min_cuda,
            # RunPod reports nominal 32 GB RTX PRO 4000 hosts as 31 GB usable.
            "minRamPerGpu": 31,
        }
        if stage == "gpu"
        else {"id": settings.runpod_cpu_type, "vcpuCount": settings.runpod_cpu_cores}
    )
    if stage == "cpu":
        payload["env"]["EMOTION_CLIPS_REMOTE_CUT_WORKERS"] = str(settings.remote_cut_workers)
        payload["env"]["EMOTION_CLIPS_REMOTE_UPLOAD_WORKERS"] = str(settings.remote_upload_workers)
        if settings.remote_vosk_cache_manifest:
            payload["env"]["EMOTION_CLIPS_REMOTE_VOSK_CACHE_MANIFEST"] = settings.remote_vosk_cache_manifest
        if settings.runpod_cpu_global_volume:
            payload["mounts"] = {
                "global": [{"volumeId": settings.runpod_cpu_global_volume, "path": "/model-cache"}]
            }
            payload["env"]["EMOTION_CLIPS_REMOTE_MODEL_CACHE"] = "/model-cache/emotion-studio/models"
    return payload


def reconcile(
    s: Session,
    tenant: Tenant,
    job_id: str,
    store: RemoteStorage | None = None,
    provider: RunPod | None = None,
) -> RemoteMediaJob:
    """One bounded lifecycle step; persist launch intent before the non-idempotent POST."""
    s.scalar(select(Tenant).where(Tenant.id == tenant.id).with_for_update())
    job = get_job(s, tenant, job_id, lock=True)
    if job.status in TERMINAL:
        return job
    store, provider = store or RemoteStorage(), provider or RunPod()
    if (
        job.state.get("only") == "gpu"
        and job.state.get("stage") == "cpu"
        and job.state.get("gpu", {}).get("verified")
    ):
        # an analysis ends with its verified GPU part; an older coordinator on the same database
        # moves it on to a CPU stage anyway: take back anything queued for that, and finish it
        cpu = job.state.get("cpu") or {}
        lane = s.get(RemoteMediaJob, cpu["lane"]) if cpu.get("lane") else None
        if lane is not None and cpu.get("seq") and lane.status not in TERMINAL:
            from .remote_lanes import cancel_item

            cancel_item(store, lane, int(cpu["seq"]))
        job.state = {**job.state, "stage": "gpu"}
        job.status, job.error = "completed", None
        return job
    if job.state.get("lane"):  # a shared machine (services/remote_lanes.py)
        from .remote_lanes import reconcile_lane

        return reconcile_lane(s, tenant, job, store, provider)

    def finish() -> RemoteMediaJob:
        if job.state.get("members"):
            sync_batch_members(s, tenant, job, store)
        return job

    spec = JobSpec.model_validate(job.spec)
    state = copy.deepcopy(job.state)
    stage = state["stage"]
    details = state.setdefault(stage, {"attempt": 1})
    details.setdefault("name", f"emotion-{job.id}-{stage}-{details['attempt']}")
    root = stage_root(spec, stage, details)
    bootstrap = store.read_json(f"{root}/bootstrap.json")
    progress = store.read_json(f"{root}/progress.json")
    if progress:
        job.progress = progress
        details["worker_seen"] = True
        details["worker_steps"] = progress.get("steps", [])
    elif bootstrap and not details.get("worker_seen"):
        job.progress = bootstrap
    if bootstrap:
        details["bootstrap_steps"] = bootstrap.get("steps", [])
    if bootstrap or progress:
        details["steps"] = details.get("bootstrap_steps", []) + details.get("worker_steps", [])
    if bootstrap and bootstrap.get("failed"):
        state["failure"] = f"{stage.upper()} dependency installation failed"
    job.updated_at = datetime.now(UTC)
    done = store.read_json(f"{root}/done.json")
    failed = store.read_json(f"{root}/error.json")
    if done and not details.get("verified"):
        try:
            validate_result(store, done, spec, stage)
        except ValueError:
            state["failure"] = f"{stage.upper()} result failed integrity checks"
        else:
            details["verified"] = True
            details["result_uri"] = f"{root}/done.json"
            details["processing_seconds"] = done["elapsed_seconds"]
    if failed and not details.get("verified"):
        state["failure"] = f"{stage.upper()} stage failed ({failed.get('error_type', 'unknown')})"
    if state.get("lanes"):  # a Library job on the shared machines: no machine of its own
        from .remote_lanes import step_in_lane

        step_in_lane(s, tenant, job, state, stage, details, spec, root, store)
        job.state = state
        return finish()
    pod = provider.get(details["pod_id"]) if details.get("pod_id") else provider.find(details["name"])
    if pod:
        details["pod_id"] = pod["id"]
        details["provider_status"] = pod.get("status", "UNKNOWN")
        if pod.get("startedAt"):
            details["started_at"] = pod["startedAt"]
        details["stop_at"] = pod.get("stopAt", details.get("stop_at"))
        if stage == "cpu":
            details["allocated_cores"] = (pod.get("cpu") or {}).get(
                "vcpuCount", details.get("allocated_cores")
            )
    attempted = details.get("attempted_at")
    expired = (
        attempted
        and (datetime.now(UTC) - datetime.fromisoformat(attempted)).total_seconds()
        > get_settings().remote_stage_timeout_seconds
    )
    if expired and not details.get("verified"):
        state["failure"] = f"{stage.upper()} stage exceeded its time limit"
    if pod and pod.get("status") in {"STOPPED", "EXITED", "FAILED", "TERMINATED"} and not done:
        state["failure"] = f"{stage.upper()} pod stopped without a verified result"
    cleanup = details.get("verified") or state.get("failure") or job.status == "cancelling"
    if cleanup:
        if pod:
            provider.terminate(pod["id"], details["name"])
            details["termination_requested_at"] = now_iso()
            job.status = "cancelling" if job.status == "cancelling" else "cleaning_up"
        elif attempted and not details.get("pod_id") and not _never_created(attempted):
            # A timed-out POST might have created a pod that is not visible yet. Never assume absent.
            job.error = "Creation outcome unresolved; inspect RunPod and reconcile the owned pod"
        else:
            details["ended_at"] = now_iso()
            if job.status == "cancelling":
                job.status = "cancelled"
            elif state.get("failure"):
                job.status, job.error = "failed", state["failure"]
            elif stage == "gpu" and state.get("only") == "gpu":  # an analysis: no CPU stage
                job.status = "completed"
            elif stage == "gpu":
                state["stage"], state["cpu"] = "cpu", {"attempt": 1}
                job.status, job.progress = "queued", {}
            else:
                job.status = "completed"
    elif pod:
        job.status = "running"
    elif attempted:
        job.status = "reconciling"
        job.error = "Waiting to reconcile pod creation; no duplicate pod will be launched"
    else:
        job = launch(s, tenant, job, state, stage, lambda: pod_payload(spec, stage, details, state), provider)
        return finish()
    job.state = state
    return finish()


def launch(
    s: Session,
    tenant: Tenant,
    job: RemoteMediaJob,
    state: dict[str, Any],
    stage: str,
    payload_for: Callable[[], dict[str, Any]],
    provider: RunPod,
    *,
    serialize: bool = True,
) -> RemoteMediaJob:
    """Quote, then create the pod for a job's stage (or a shared machine). The launch intent is
    saved before the POST, so a lost response never launches a second pod. `serialize`: wait while
    another of the team's recordings has a machine of its own."""
    job_id = job.id
    details = state[stage]
    # Serialize paid jobs within a tenant, including across coordinator processes.
    s.scalar(select(Tenant).where(Tenant.id == tenant.id).with_for_update())
    if serialize:
        other = s.scalar(
            select(RemoteMediaJob.id)
            .join(Project)
            .where(
                Project.tenant_id == tenant.id,
                RemoteMediaJob.id != job.id,
                RemoteMediaJob.status.in_(
                    {"launching", "running", "cleaning_up", "reconciling", "cancelling"}
                ),
            )
            .limit(1)
        )
        if other:
            job.status = "queued"
            job.progress = {"step": "Queued behind another recording", "updated_at": now_iso()}
            job.state = state
            return job
    settings = get_settings()
    # the price limits always apply: with no candidates listed, to the one configured GPU
    candidates = settings.runpod_gpu_candidates or [settings.runpod_gpu_type]
    if stage == "gpu":
        catalog = provider.request("GET", "/catalog/gpus?include=AVAILABILITY&product=POD")
        eligible = [
            g
            for g in catalog["gpus"]
            if g["id"] in candidates
            and g.get("secure")
            and g.get("availability") in {"LOW", "MEDIUM", "HIGH"}
            and g.get("price", {}).get("secure", float("inf")) <= settings.runpod_max_gpu_hourly_usd
            and g["id"] not in state.get("rejected_gpu_types", [])
        ]
        if not eligible:
            job.status, job.error = (
                "failed",
                "No approved GPU is currently available within the price limit",
            )
            job.state = state
            return job
        chosen = min(eligible, key=lambda item: item["price"]["secure"])
        details["gpu_type"], details["quoted_hourly_usd"] = chosen["id"], chosen["price"]["secure"]
    if stage == "cpu":
        catalog = provider.request("GET", "/catalog/cpus")
        chosen = next((c for c in catalog["cpus"] if c["id"] == settings.runpod_cpu_type), None)
        if chosen is None:
            job.status, job.error = "failed", "The configured CPU type is not offered by RunPod"
            job.state = state
            return job
        price = chosen["price"]["securePerVcpu"] * settings.runpod_cpu_cores
        if price > settings.runpod_max_cpu_hourly_usd + 0.000001:
            job.status, job.error = "failed", "CPU quote exceeds the approved hourly limit"
            job.state = state
            return job
        details["quoted_hourly_usd"] = price
    try:  # signing links etc.: nothing is launched yet, so a failure here ends cleanly
        payload = payload_for()
    except Exception as exc:
        logger.error("run %s: could not prepare the %s pod (%s)", job.id, stage, type(exc).__name__)
        job.status, job.error = (
            "failed",
            f"Could not prepare the {stage.upper()} pod ({type(exc).__name__})",
        )
        job.state = state
        return job
    if stage == "gpu" and details.get("gpu_type"):
        payload["gpu"]["id"] = details["gpu_type"]
    details["attempted_at"] = now_iso()
    job.state, job.status = state, "launching"
    # Other coordinators now see attempted_at, even if this process dies during POST.
    s.commit()
    try:
        created = provider.create(payload)
    except RunPodError as exc:
        job = get_job(s, tenant, job_id, lock=True)
        if exc.capacity and stage == "gpu":
            state = copy.deepcopy(job.state)
            rejected = state[stage]
            rejected["ended_at"] = now_iso()
            state.setdefault("rejected_gpu_types", []).append(rejected["gpu_type"])
            state.setdefault("history", []).append({"stage": stage, **rejected})
            state[stage] = {"attempt": rejected["attempt"] + 1}
            job.state, job.status = state, "queued"
            job.error = "GPU capacity unavailable; trying the next approved GPU within the price limit"
            return job
        if exc.status in {400, 402, 403, 404, 409, 422}:
            state = copy.deepcopy(job.state)
            state[stage]["ended_at"] = now_iso()
            job.state, job.status = state, "failed"
            job.error = f"RunPod rejected placement (HTTP {exc.status}); no replacement was launched"
            return job
        job.error = "Pod creation response unavailable. Reconcile in RunPod before retrying."
        return job
    job = get_job(s, tenant, job_id, lock=True)
    state = copy.deepcopy(job.state)
    state[stage]["pod_id"] = created["id"]
    state[stage]["provider_status"] = created.get("status", "PROVISIONING")
    state[stage]["stop_at"] = created.get("stopAt", payload["stopAt"])
    if stage == "cpu":
        state[stage]["allocated_cores"] = (created.get("cpu") or {}).get(
            "vcpuCount", settings.runpod_cpu_cores
        )
    if job.status != "cancelling":
        job.status = "running"
    if settings.runpod_bootstrap:
        job.progress = {"step": "Installing worker and models", "updated_at": now_iso()}
    job.error = None
    job.state = state
    return job


def reconcile_all(store: RemoteStorage | None = None, provider: RunPod | None = None) -> int:
    """One coordinator pass over every team's open jobs (not only the default team's), each in
    its own transaction; one job's failure doesn't stop the others. Returns the jobs looked at."""
    from ..db import session_scope

    with session_scope() as s:
        ids = list(
            s.execute(
                select(Project.tenant_id, RemoteMediaJob.id)
                .join(Project)
                .where(RemoteMediaJob.status.not_in(TERMINAL))
            ).tuples()
        )
    for tenant_id, job_id in ids:
        try:
            with session_scope() as s:
                reconcile(s, s.get_one(Tenant, tenant_id), job_id, store, provider)
        except Exception as exc:
            # Never print provider payloads, which can contain injected secrets.
            logger.error(
                "Coordinator step failed for job %s (%s); will reconcile", job_id, type(exc).__name__
            )
    return len(ids)


# a pod RunPod still doesn't list (by its unique name) this long after its stage's time limit
# was never created: the job may end, so it no longer holds up the team's other jobs
CREATION_GRACE_S = 900


def _never_created(attempted: str) -> bool:
    waited = (datetime.now(UTC) - datetime.fromisoformat(attempted)).total_seconds()
    return waited > get_settings().remote_stage_timeout_seconds + CREATION_GRACE_S


def elapsed_seconds(details: dict[str, Any]) -> float:
    """Allocation wall time estimate; not provider billing or GPU utilization. A recording on a
    shared machine has no machine of its own (its lane's row has the machine's time)."""
    start = details.get("started_at") or details.get("attempted_at")
    if not details.get("pod_id"):
        return 0.0
    if not start:
        return 0.0
    end = datetime.fromisoformat(details["ended_at"]) if details.get("ended_at") else datetime.now(UTC)
    return max(0.0, (end - datetime.fromisoformat(start)).total_seconds())
