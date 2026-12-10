"""Postgres-backed coordinator, independent of either disposable processing pod."""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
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

TERMINAL = {"draft", "completed", "failed", "cancelled"}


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
        source = store.pin(canonical_gcs_uri(source_uri, settings.gcs_bucket))
    except ValueError as exc:
        raise UserError(str(exc)) from exc
    options = AnalysisOptions(
        diarization_model=settings.remote_diarization_model,
        vosk_model=settings.remote_vosk_model,
        cpu_workers=min(settings.remote_cpu_workers, settings.runpod_cpu_cores),
        categories_sha256=digest_file(settings.categories_path),
    )
    key = hashlib.sha256(
        json.dumps({"source": source.model_dump(), "options": options.model_dump()}, sort_keys=True).encode()
    ).hexdigest()
    existing = s.scalar(
        select(RemoteMediaJob).where(
            RemoteMediaJob.project_id == project.id, RemoteMediaJob.request_key == key
        )
    )
    if existing:
        return existing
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


def start_job(job: RemoteMediaJob) -> None:
    """Explicit paid-start boundary; preserve successful GPU results on a CPU retry."""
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
    job.state, job.status, job.error = state, "queued", None
    job.progress = {}


def cancel_job(job: RemoteMediaJob) -> None:
    """Request cleanup; cancellation is complete only after owned compute is confirmed gone."""
    if job.status in {"completed", "cancelled"}:
        return
    job.status = "cancelled" if job.status == "draft" else "cancelling"


def pod_payload(spec: JobSpec, stage: str, details: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Use prepared templates for images/secrets; only non-secret job arguments travel here."""
    settings = get_settings()
    deadline = datetime.now(UTC) + timedelta(seconds=settings.remote_stage_timeout_seconds)
    command = [
        "python",
        "-m",
        "emotion_clips.worker.remote",
        "stage",
        "--spec",
        f"{spec.output_uri}/spec.json",
        "--stage",
        stage,
        "--attempt",
        str(details["attempt"]),
    ]
    if stage == "cpu":
        command += ["--analysis-result", f"{stage_root(spec, 'gpu', state['gpu'])}/done.json"]
    payload: dict[str, Any] = {
        "name": details["name"],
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
        boot = bootstrap_payload(command, stage)
        payload.pop("templateId")
        payload["env"].update(boot.pop("env"))
        payload.update(boot)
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
    return payload


def reconcile(
    s: Session,
    tenant: Tenant,
    job_id: str,
    store: RemoteStorage | None = None,
    provider: RunPod | None = None,
) -> RemoteMediaJob:
    """One bounded lifecycle step; persist launch intent before the non-idempotent POST."""
    job = get_job(s, tenant, job_id, lock=True)
    if job.status in TERMINAL:
        return job
    store, provider = store or RemoteStorage(), provider or RunPod()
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
        elif attempted and not details.get("pod_id"):
            # A timed-out POST might have created a pod that is not visible yet. Never assume absent.
            job.error = "Creation outcome unresolved; inspect RunPod and reconcile the owned pod"
        else:
            details["ended_at"] = now_iso()
            if job.status == "cancelling":
                job.status = "cancelled"
            elif state.get("failure"):
                job.status, job.error = "failed", state["failure"]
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
        settings = get_settings()
        if settings.runpod_gpu_candidates and stage == "gpu":
            catalog = provider.request("GET", "/catalog/gpus?include=AVAILABILITY&product=POD")
            eligible = [
                g
                for g in catalog["gpus"]
                if g["id"] in settings.runpod_gpu_candidates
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
        if settings.runpod_gpu_candidates and stage == "cpu":
            catalog = provider.request("GET", "/catalog/cpus")
            chosen = next(c for c in catalog["cpus"] if c["id"] == settings.runpod_cpu_type)
            price = chosen["price"]["securePerVcpu"] * settings.runpod_cpu_cores
            if price > settings.runpod_max_cpu_hourly_usd + 0.000001:
                job.status, job.error = "failed", "CPU quote exceeds the approved hourly limit"
                job.state = state
                return job
            details["quoted_hourly_usd"] = price
        details["attempted_at"] = now_iso()
        job.state, job.status = state, "launching"
        # Other coordinators now see attempted_at, even if this process dies during POST.
        s.commit()
        try:
            payload = pod_payload(spec, stage, details, state)
            if stage == "gpu" and details.get("gpu_type"):
                payload["gpu"]["id"] = details["gpu_type"]
            created = provider.create(payload)
        except RunPodError as exc:
            job = get_job(s, tenant, job_id, lock=True)
            if exc.capacity and stage == "gpu" and settings.runpod_gpu_candidates:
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


def elapsed_seconds(details: dict[str, Any]) -> float:
    """Allocation wall time estimate; not provider billing or GPU utilization."""
    start = details.get("started_at") or details.get("attempted_at")
    if not details.get("pod_id"):
        return 0.0
    if not start:
        return 0.0
    end = datetime.fromisoformat(details["ended_at"]) if details.get("ended_at") else datetime.now(UTC)
    return max(0.0, (end - datetime.fromisoformat(start)).total_seconds())
