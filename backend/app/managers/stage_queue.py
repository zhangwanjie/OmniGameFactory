"""SQLite/SQLAlchemy CAS queue using existing Job and JobEvent, never a memory queue."""
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import time
from uuid import uuid4

from sqlalchemy import select, update, text
from app.models.job import Job
from app.models.job_event import JobEvent
from app.models.job_stage import JobStage, StageArtifact
from app.services.resident_handoff import KEY, disposition, settled, validate_record

WORKFLOW = "asset_fixture_v12"
ELIGIBLE = ("PENDING", "WAITING_MODEL")
ACTIVE = ("CLAIMED", "RUNNING")
STATES = frozenset((*ELIGIBLE, *ACTIVE, "COMPLETED", "FAILED", "CANCELLED", "OUTCOME_UNKNOWN"))


class StageConflict(RuntimeError):
    pass


def now():
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class StageDefinition:
    stage_type: str
    model_key: str | None = None
    dependencies: tuple[str, ...] = ()


@dataclass(frozen=True)
class StageClaim:
    stage_id: str
    job_id: str
    claim_owner: str
    claim_token: str
    execution_id: str
    attempt: int


def event(stage, kind, **details):
    return {"id": str(uuid4()), "event_type": kind, "message": kind,
            "details": {"stage_id": stage.stage_id, "stage_type": stage.stage_type,
                        "execution_id": stage.execution_id, "attempt": stage.attempt, **details},
            "created_at": now().isoformat()}


def claim_of(row):
    return StageClaim(row.stage_id, row.job_id, row.claim_owner, row.claim_token,
                      row.execution_id, row.attempt)


def view(row):
    import copy
    result = {n: copy.deepcopy(getattr(row, n)) for n in ("stage_id", "job_id", "stage_type", "sequence",
        "model_key", "status", "dependencies", "input_artifacts", "output_artifacts",
        "claim_owner", "attempt", "execution_id", "version", "checkpoint", "cleanup_status",
        "error")}
    if result["checkpoint"].get("operation_binding"):
        result["checkpoint"]["operation_binding"].pop("claim_token", None)
    if result["checkpoint"].get("binding"):
        result["checkpoint"]["binding"].pop("claim_token", None)
    result['resource_disposition'] = disposition(row)
    return result


class StageQueue:
    def __init__(self, sessions, *, clock=time.time, claim_seconds=300, lease_validator=None,
                 publish_events=True, evidence_level='offline_fixture', allowed_workflows=None):
        if type(claim_seconds) not in (int, float) or not math.isfinite(claim_seconds) or claim_seconds <= 0:
            raise ValueError("Invalid claim deadline")
        self.sessions = sessions
        self.clock = clock
        self.claim_seconds = claim_seconds
        self.lease_validator = lease_validator
        self.publish_events = publish_events
        self.last_publish_error = None
        if evidence_level not in {'offline_fixture','real_lifecycle_validation'}:
            raise ValueError('Unknown host evidence level')
        self.evidence_level=evidence_level
        self.allowed_workflows=frozenset(allowed_workflows or [WORKFLOW])

    async def get(self, stage_id):
        async with self.sessions() as db:
            row = await db.get(JobStage, stage_id)
            if row is None:
                raise StageConflict("Unknown stage")
            return row

    async def stages(self, job_id=None):
        async with self.sessions() as db:
            q = select(JobStage).order_by(JobStage.sequence, JobStage.created_at, JobStage.stage_id)
            if job_id is not None:
                q = q.where(JobStage.job_id == job_id)
            return list((await db.execute(q)).scalars())

    async def _dependencies(self, db, row):
        if not row.dependencies:
            return []
        parents = list((await db.execute(select(JobStage).where(
            JobStage.stage_id.in_(row.dependencies), JobStage.job_id == row.job_id))).scalars())
        if len(parents) != len(row.dependencies) or any(
            p.status != "COMPLETED" or not settled(p) for p in parents):
            raise StageConflict("Dependencies are not complete with settled resources")
        return [a for p in sorted(parents, key=lambda p: p.sequence) for a in p.output_artifacts]

    async def _refresh_job(self, db, job_id):
        job = await db.get(Job, job_id)
        rows = list((await db.execute(select(JobStage).where(JobStage.job_id == job_id)
                    .execution_options(populate_existing=True))).scalars())
        if not rows or job is None:
            return
        counts = {s: sum(r.status == s for r in rows) for s in sorted(STATES)}
        cleanup_failed = any(r.cleanup_status == "failed" for r in rows)
        result = dict(job.result or {})
        result.update(mode=result.get('mode',WORKFLOW), stage_summary={"total": len(rows), "counts": counts,
            "cleanup_failed": cleanup_failed,
            "blocked_reason": "OUTCOME_UNKNOWN" if counts["OUTCOME_UNKNOWN"] else None})
        result['stage_summary']['resources'] = {r.stage_id: disposition(r) for r in rows}
        if not result['stage_summary']['blocked_reason']:
            resources = set(result['stage_summary']['resources'].values())
            result['stage_summary']['blocked_reason'] = ('RESOURCE_UNKNOWN' if 'UNKNOWN' in resources
                else 'RESOURCE_PENDING' if counts['COMPLETED'] == len(rows) and 'PENDING' in resources else None)
        job.result = result
        if job.status == "cancelled":
            return
        job.progress = int(counts["COMPLETED"] * 100 / len(rows))
        if counts["FAILED"] or cleanup_failed:
            job.status, job.error = "failed", "Stage failure or model cleanup failed"
            job.finished_at = now()
        elif counts["COMPLETED"] == len(rows) and all(
                settled(r) for r in rows):
            job.status, job.progress, job.error = "succeeded", 100, None
            if job.finished_at is None:
                job.finished_at = now()
        else:
            job.progress = min(job.progress, 99)
            job.status = "running" if any(r.attempt for r in rows) else "queued"
            job.error, job.finished_at = None, None
            if job.status == "running" and job.started_at is None:
                job.started_at = now()

    async def create_stages(self, job_id, definitions):
        definitions = tuple(definitions)
        names = [d.stage_type for d in definitions]
        if not definitions or len(set(names)) != len(names):
            raise ValueError("Stage types must be nonempty and unique")
        seen = set()
        for d in definitions:
            if not d.stage_type or len(set(d.dependencies)) != len(d.dependencies) or not set(d.dependencies) <= seen:
                raise ValueError("Dependencies must name prior stages in this job")
            seen.add(d.stage_type)
        ids = {n: str(uuid4()) for n in names}
        async with self.sessions() as db:
            job = await db.get(Job, job_id)
            if job is None or (job.result or {}).get("mode") not in self.allowed_workflows:
                raise StageConflict("Job is not a staged fixture workflow")
            if (await db.execute(select(JobStage.stage_id).where(JobStage.job_id == job_id))).first():
                raise StageConflict("Stages already exist")
            for i, d in enumerate(definitions, 1):
                row = JobStage(stage_id=ids[d.stage_type], job_id=job_id, stage_type=d.stage_type,
                    sequence=i, model_key=d.model_key, dependencies=[ids[n] for n in d.dependencies],
                    status="PENDING", attempt=0, version=0, input_artifacts=[], output_artifacts=[],
                    checkpoint={}, cleanup_status="not_required", pending_events=[])
                row.pending_events = [event(row, "stage.created")]
                db.add(row)
            await db.flush()
            await self._refresh_job(db, job_id)
            await db.commit()
        await self._publish()
        return await self.stages(job_id)

    async def claim_next(self, owner, job_id=None, *, exclude_stage_ids=()):
        if not owner:
            raise ValueError("Claim owner required")
        async with self.sessions() as db:
            query = select(JobStage).join(Job, Job.id == JobStage.job_id).where(
                JobStage.status.in_(ELIGIBLE), Job.status.in_(['queued','running']))
            # Filter dependencies before LIMIT, so many blocked children cannot hide
            # a runnable CPU stage beyond the first page. Final checks still run in CAS.
            query = query.where(text("""NOT EXISTS (
                SELECT 1 FROM json_each(job_stages.dependencies) AS dep
                LEFT JOIN job_stages AS parent ON parent.stage_id=dep.value
                WHERE parent.stage_id IS NULL OR parent.job_id != job_stages.job_id
                OR parent.status != 'COMPLETED'
                OR parent.cleanup_status NOT IN ('verified','not_required','retained'))"""))
            if job_id is not None:
                query = query.where(JobStage.job_id == job_id)
            if exclude_stage_ids:
                query = query.where(JobStage.stage_id.not_in(exclude_stage_ids))
            candidates = list((await db.execute(query.order_by(JobStage.sequence,
                JobStage.created_at, JobStage.stage_id).limit(128))).scalars())
        for candidate in candidates:
            if candidate.stage_id in exclude_stage_ids:
                continue
            if candidate.status not in ELIGIBLE:
                continue
            async with self.sessions() as db:
                row = await db.get(JobStage, candidate.stage_id)
                job = await db.get(Job, row.job_id)
                if row.status not in ELIGIBLE or job.status not in {"queued", "running"}:
                    continue
                try:
                    inputs = await self._dependencies(db, row)
                except StageConflict:
                    continue
                version = row.version
                token, execution = str(uuid4()), str(uuid4())
                pending = list(row.pending_events)
                row.execution_id, row.attempt = execution, row.attempt + 1
                pending.append(event(row, "stage.claimed", claim_owner=owner))
                # End read transaction before CAS; no reliance on a Python lock.
                await db.rollback()
                updated = await db.execute(update(JobStage).where(
                    JobStage.stage_id == candidate.stage_id, JobStage.version == version,
                    JobStage.status.in_(ELIGIBLE), JobStage.invocation_started_at.is_(None),
                    select(Job.id).where(Job.id == candidate.job_id,
                        Job.status.in_(["queued", "running"])).exists()
                ).values(status="CLAIMED", claim_owner=owner, claim_token=token,
                    claim_deadline=self.clock() + self.claim_seconds, execution_id=execution,
                    attempt=candidate.attempt + 1, version=version + 1, input_artifacts=inputs,
                    updated_at=now(), pending_events=pending).execution_options(synchronize_session=False))
                if updated.rowcount != 1:
                    await db.rollback()
                    continue
                await self._refresh_job(db, candidate.job_id)
                await db.commit()
            await self._publish()
            return claim_of(await self.get(candidate.stage_id))
        return None

    def _check_claim(self, row, claim, allowed, *, allow_expired=False):
        if (not isinstance(claim, StageClaim) or row.stage_id != claim.stage_id or row.job_id != claim.job_id
                or row.claim_token != claim.claim_token or not claim.claim_token
                or row.execution_id != claim.execution_id or row.claim_owner != claim.claim_owner
                or row.attempt != claim.attempt or row.status not in allowed):
            raise StageConflict("Stale claim token/execution")
        if not allow_expired and (row.claim_deadline is None or self.clock() >= row.claim_deadline):
            raise StageConflict("Claim expired")

    def _check_lease(self, row, lease):
        if row.model_key is None:
            if lease is not None:
                raise StageConflict("CPU stage cannot consume a model lease")
            return
        if lease is None or self.lease_validator is None:
            raise StageConflict("Model lease validator required")
        self.lease_validator(lease)
        if (lease.model_key != row.model_key or lease.stage_id != row.stage_id
                or lease.lease_epoch != row.lease_epoch or lease.operation_id != row.model_operation_id):
            raise StageConflict("Model lease epoch/operation mismatch")

    async def assert_claim(self, claim, *, lease=None, allowed=("RUNNING",)):
        row = await self.get(claim.stage_id)
        async with self.sessions() as db:
            job = await db.get(Job, row.job_id)
            if job is None or job.status == "cancelled":
                raise StageConflict("Job cancelled")
        self._check_claim(row, claim, allowed)
        self._check_lease(row, lease)
        return row

    async def _change(self, claim, allowed, values, kind, *, allow_expired=False, details=None):
        async with self.sessions() as db:
            row = await db.get(JobStage, claim.stage_id)
            self._check_claim(row, claim, allowed, allow_expired=allow_expired)
            pending = list(row.pending_events) + [event(row, kind, **(details or {}))]
            statement = update(JobStage).where(
                JobStage.stage_id == row.stage_id, JobStage.version == row.version,
                JobStage.claim_token == claim.claim_token, JobStage.execution_id == claim.execution_id,
                JobStage.status.in_(allowed)
            )
            if "status" in values and values["status"] not in {"FAILED", "OUTCOME_UNKNOWN", "CANCELLED"}:
                statement = statement.where(select(Job.id).where(Job.id == row.job_id, Job.status != "cancelled").exists())
            result = await db.execute(statement.values(**values, pending_events=pending,
                version=row.version + 1, updated_at=now()).execution_options(synchronize_session=False))
            if result.rowcount != 1:
                raise StageConflict("Stage CAS lost")
            await self._refresh_job(db, row.job_id)
            await db.commit()
        await self._publish()
        return await self.get(claim.stage_id)

    async def release_claim(self, claim, *, waiting_model=False, reason=""):
        row = await self.get(claim.stage_id)
        if row.invocation_started_at is not None or row.model_operation_id is not None:
            raise StageConflict("Started invocation or bound operation cannot be silently requeued")
        return await self._change(claim, ("CLAIMED",), {
            "status": "WAITING_MODEL" if waiting_model else "PENDING",
            "claim_owner": None, "claim_token": None, "claim_deadline": None,
            "execution_id": None, "error": reason,
        }, "stage.waiting_model" if waiting_model else "stage.recovered")

    async def renew_claim(self, claim, *, ttl_seconds=None, lease=None):
        ttl = self.claim_seconds if ttl_seconds is None else ttl_seconds
        if type(ttl) not in (int,float) or not math.isfinite(ttl) or ttl <= 0:
            raise StageConflict('Invalid claim renewal TTL')
        async with self.sessions() as db:
            row = await db.get(JobStage, claim.stage_id)
            self._check_claim(row, claim, ACTIVE)
            if row.status=='RUNNING' or row.model_operation_id is not None:
                self._check_lease(row,lease)
            statement = update(JobStage).where(
                JobStage.stage_id == row.stage_id, JobStage.version == row.version,
                JobStage.claim_token == claim.claim_token, JobStage.execution_id == claim.execution_id,
                JobStage.status.in_(ACTIVE), JobStage.claim_deadline > self.clock(),
                select(Job.id).where(Job.id == row.job_id, Job.status != 'cancelled').exists()
            )
            if lease is not None:
                statement = statement.where(JobStage.lease_epoch==lease.lease_epoch,
                                            JobStage.model_operation_id==lease.operation_id)
            result = await db.execute(statement.values(claim_deadline=max(row.claim_deadline,self.clock()+ttl),
                     updated_at=now(), version=row.version+1).execution_options(synchronize_session=False))
            if result.rowcount != 1:
                raise StageConflict('Claim renewal CAS failed')
            await db.commit()
        return await self.get(claim.stage_id)

    async def bind_operation(self,claim,lease):
        """CAS persist before LOADING side effects; repeat same binding is a no-op."""
        async with self.sessions() as db:
            row=await db.get(JobStage,claim.stage_id)
            self._check_claim(row,claim,('CLAIMED',))
            await self._dependencies(db,row)
            if row.model_key is None or lease is None or self.lease_validator is None:
                raise StageConflict('Model operation binding requires a lease')
            try:
                self.lease_validator(lease)
            except RuntimeError as error:
                raise StageConflict('Operation binding lease rejected: '+str(error)) from error
            if (lease.stage_id!=row.stage_id or lease.model_key!=row.model_key
                    or lease.lease_owner!=claim.claim_owner):
                raise StageConflict('Operation binding target/worker mismatch')
            binding={'stage_id':row.stage_id,'claim_token':claim.claim_token,
                     'model_key':row.model_key,'model_operation_id':lease.operation_id,
                     'lease_epoch':lease.lease_epoch,'worker_id':claim.claim_owner}
            prior=(row.checkpoint or {}).get('operation_binding')
            if prior is not None:
                if (any(prior.get(k)!=v for k,v in binding.items())
                        or row.lease_epoch!=lease.lease_epoch or row.model_operation_id!=lease.operation_id):
                    raise StageConflict('Stage already bound to another operation')
                return row
            if row.lease_epoch is not None or row.model_operation_id is not None:
                raise StageConflict('Stage already bound')
            binding['operation_started_at']=now().isoformat()
            checkpoint={**(row.checkpoint or {}),'operation_binding':binding}
            pending=list(row.pending_events)+[event(row,'stage.operation_bound',
                model_operation_id=lease.operation_id,lease_epoch=lease.lease_epoch)]
            changed=await db.execute(update(JobStage).where(
                JobStage.stage_id==row.stage_id,JobStage.version==row.version,
                JobStage.status=='CLAIMED',JobStage.claim_token==claim.claim_token,
                JobStage.execution_id==claim.execution_id,JobStage.lease_epoch.is_(None),
                JobStage.model_operation_id.is_(None),JobStage.claim_deadline>self.clock(),
                select(Job.id).where(Job.id==row.job_id,Job.status!='cancelled').exists()
            ).values(lease_epoch=lease.lease_epoch,model_operation_id=lease.operation_id,
                     checkpoint=checkpoint,cleanup_status='pending',pending_events=pending,
                     version=row.version+1,updated_at=now()).execution_options(synchronize_session=False))
            if changed.rowcount!=1:raise StageConflict('Operation binding CAS lost')
            await db.commit()
        await self._publish()
        return await self.get(claim.stage_id)

    async def start(self, claim, lease=None):
        row = await self.get(claim.stage_id)
        async with self.sessions() as db:
            await self._dependencies(db, row)
        if row.model_key is not None:
            if lease is None or self.lease_validator is None:
                raise StageConflict("Model stage requires ModelManager lease")
            self.lease_validator(lease)
            if lease.model_key != row.model_key or lease.stage_id != row.stage_id:
                raise StageConflict("Lease target mismatch")
        elif lease is not None:
            raise StageConflict("CPU stage received a model lease")
        if row.lease_epoch is not None:
            self._check_lease(row,lease)
        return await self._change(claim, ("CLAIMED",), {
            "status": "RUNNING", "lease_epoch": lease.lease_epoch if lease else None,
            "model_operation_id": lease.operation_id if lease else None,
            "cleanup_status": "pending" if lease else "not_required",
        }, "stage.started")

    async def invocation_started(self, claim, lease):
        await self.assert_claim(claim, lease=lease)
        return await self._change(claim, ("RUNNING",),
            {"invocation_started_at": now()}, "stage.progress", details={"phase": "invocation_started"})

    def _manifest_binding(self, row, manifest):
        expected = {"job_id": row.job_id, "stage_id": row.stage_id,
                    "execution_id": row.execution_id, "attempt": row.attempt,
                    "claim_token": row.claim_token, "input_artifacts": row.input_artifacts,
                    "lease_epoch": row.lease_epoch, "model_operation_id": row.model_operation_id}
        if manifest.get("binding") != expected or manifest.get("evidence_level") != self.evidence_level:
            raise StageConflict("Checkpoint binding mismatch")

    async def complete(self, claim, manifest, *, lease=None):
        async with self.sessions() as db:
            row = await db.get(JobStage, claim.stage_id)
            self._check_claim(row, claim, ("RUNNING",))
            self._check_lease(row, lease)
            self._manifest_binding(row, manifest)
            await self._complete_row(db, row, manifest)
            await db.commit()
        await self._publish()

    async def assert_released_claim(self,claim,confirmation):
        from app.services.resource_monitor import ReleaseConfirmation
        if not isinstance(confirmation,ReleaseConfirmation):raise StageConflict('Verified release confirmation required')
        row=await self.get(claim.stage_id)
        self._check_claim(row,claim,('RUNNING',))
        proof=confirmation.evidence
        if (proof.model_key!=row.model_key or proof.stage_id!=row.stage_id or proof.lease_owner!=row.claim_owner or proof.lease_epoch!=row.lease_epoch
                or proof.operation_id!=row.model_operation_id):raise StageConflict('Release checkpoint binding mismatch')
        async with self.sessions() as db:
            job=await db.get(Job,row.job_id)
            if job is None or job.status=='cancelled':raise StageConflict('Job cancelled')
        return row

    async def complete_released(self,claim,manifest,confirmation):
        await self.assert_released_claim(claim,confirmation)
        async with self.sessions() as db:
            row=await db.get(JobStage,claim.stage_id)
            self._check_claim(row,claim,('RUNNING',));self._manifest_binding(row,manifest)
            await self._complete_row(db,row,manifest,cleanup_verified=True)
            await db.commit()
        await self._publish()

    async def complete_retained(self, claim, manifest, receipt, models):
        """Commit outputs + intentional residency + outbox in one Stage CAS.

        Keep the existing lease locked until this returns, then detach_retained.
        A crash before commit leaves PENDING; after commit recovery can read the
        retained record. Neither case implies release or permits another load.
        """
        from app.services.resident_handoff import ResidentHandoff
        if not isinstance(receipt, ResidentHandoff):
            raise StageConflict('Host-issued resident receipt required')
        async with self.sessions() as db:
            row = await db.get(JobStage, claim.stage_id)
            # An exact completed execution is idempotent even after Worker restart.
            self._check_claim(row, claim, ('RUNNING', 'COMPLETED'), allow_expired=row.status == 'COMPLETED')
            self._manifest_binding(row, manifest)
            record = receipt.record()
            try:
                validate_record(record, row)
            except (ValueError, TypeError) as error:
                raise StageConflict(str(error)) from error
            if row.status == 'COMPLETED':
                from app.services.resident_handoff import artifact_manifest
                if ((row.checkpoint or {}).get(KEY) != record or not settled(row)
                        or artifact_manifest(row.checkpoint) != manifest):
                    raise StageConflict('Conflicting repeated completion')
                return row
            self._check_lease(row, receipt.lease)
            models.validate_retention(receipt)
            await self._complete_row(db, row, manifest, retained=record)
            # Fence recheck immediately before the transaction is committed.
            models.validate_retention(receipt)
            await db.commit()
        await self._publish()
        return await self.get(claim.stage_id)

    async def authorize_resident_workload(self, claim, models, lease, *, directory,
                                          label, request_id, process_identity):
        """Opt-in C2.6 only: persist a budget after both Stage and lease binding."""
        import asyncio
        from app.services.resident_workload import JobWorkloadBudget
        row=await self.assert_claim(claim,lease=lease)
        async with self.sessions() as db:
            job=await db.get(Job,row.job_id)
            if ((job.result or {}).get('mode')!='resident_validation_c26'
                    or job.status!='running' or row.stage_type!='c26_job_'+label.lower()):
                raise StageConflict('Not an explicit C2.6 Job/Stage workload')
        expected={'stage_id':row.stage_id,'claim_token':claim.claim_token,'model_key':row.model_key,
                  'model_operation_id':lease.operation_id,'lease_epoch':lease.lease_epoch,
                  'worker_id':claim.claim_owner}
        binding=(row.checkpoint or {}).get('operation_binding',{})
        if any(binding.get(k)!=v for k,v in expected.items()):
            raise StageConflict('Persisted operation binding is required before authorization')
        budget=JobWorkloadBudget(directory,binding={
            'job_id':row.job_id,'stage_id':row.stage_id,'execution_id':claim.execution_id,
            'claim_token':claim.claim_token,'claim_owner':claim.claim_owner,
            'model_operation_id':lease.operation_id,'lease_epoch':lease.lease_epoch},
            lease=lease,label=label,request_id=request_id,process_identity=process_identity)
        await asyncio.to_thread(models.authorize_resident_workload,lease,budget)
        await self.assert_claim(claim,lease=models.current_operation(lease))
        return budget

    async def _complete_row(self, db, row, manifest, *, cleanup_verified=False, retained=None):
        if await self._dependencies(db, row) != row.input_artifacts:
            raise StageConflict("Input dependency set changed")
        artifacts = manifest["artifacts"]
        if not artifacts:
            raise StageConflict("Empty checkpoint")
        for artifact in artifacts:
            if artifact["job_id"] != row.job_id or artifact["stage_id"] != row.stage_id or artifact["execution_id"] != row.execution_id:
                raise StageConflict("Artifact identity mismatch")
            saved = await db.get(StageArtifact, artifact["artifact_id"])
            if saved is None:
                db.add(StageArtifact(**artifact))
            elif any(getattr(saved, k) != v for k, v in artifact.items()):
                raise StageConflict("Artifact record conflict")
        pending = list(row.pending_events) + [
            event(row, "stage.artifact_saved", artifact_ids=[a["artifact_id"] for a in artifacts]),
            event(row, "stage.completed", resource_disposition='RETAINED' if retained else (
                'RELEASED' if cleanup_verified else disposition(row)))]
        if retained is not None:
            pending.append(event(row, 'stage.resource_retained', resource_disposition='RETAINED',
                model_operation_id=row.model_operation_id, lease_epoch=row.lease_epoch,
                resident_handoff=retained))
        changed = await db.execute(update(JobStage).where(
            JobStage.stage_id == row.stage_id, JobStage.version == row.version,
            JobStage.status == row.status, JobStage.execution_id == row.execution_id,
            select(Job.id).where(Job.id == row.job_id, Job.status != "cancelled").exists()
        ).values(status="COMPLETED", cleanup_status='retained' if retained else (
                'verified' if cleanup_verified else row.cleanup_status),
            output_artifacts=[a["artifact_id"] for a in artifacts],
            checkpoint={**manifest, KEY: retained} if retained else manifest,
            completed_at=now(), updated_at=now(), pending_events=pending,
            version=row.version + 1).execution_options(synchronize_session=False))
        if changed.rowcount != 1:
            raise StageConflict("Completion CAS lost")
        await db.flush()
        await self._refresh_job(db, row.job_id)

    async def fail(self, claim, reason, *, unknown=False):
        return await self._change(claim, ACTIVE, {
            "status": "OUTCOME_UNKNOWN" if unknown else "FAILED", "error": reason,
            "claim_token": None, "claim_owner": None, "claim_deadline": None,
        }, "stage.outcome_unknown" if unknown else "stage.failed", allow_expired=True)

    async def cleanup(self, claim, release_result):
        row = await self.get(claim.stage_id)
        if KEY in (row.checkpoint or {}):
            raise StageConflict('Committed handoff is historical ownership; release belongs to the successor Stage')
        if release_result.operation_id != row.model_operation_id:
            raise StageConflict("Release operation mismatch")
        ok = release_result.status == "released"
        # Result commits remain fenced; cleanup facts may arrive after claim expiry.
        if row.claim_token == claim.claim_token:
            return await self._change(claim, ("COMPLETED", "RUNNING", "OUTCOME_UNKNOWN", "FAILED", "CANCELLED"),
                {"cleanup_status": "verified" if ok else "failed"},
                "stage.progress", allow_expired=True, details={"cleanup": release_result.status,
                    "resource_disposition": "RELEASED" if ok else "UNKNOWN"})
        # Cancellation/failure revokes result authority; resource fact is still bound to execution.
        async with self.sessions() as db:
            current = await db.get(JobStage, row.stage_id)
            if current.execution_id != claim.execution_id or current.model_operation_id != release_result.operation_id:
                raise StageConflict("Stale cleanup")
            await db.execute(update(JobStage).where(JobStage.stage_id == current.stage_id,
                JobStage.version == current.version).values(
                    cleanup_status="verified" if ok else "failed", version=current.version + 1))
            await self._refresh_job(db, current.job_id)
            await db.commit()

    async def _publish(self):
        if self.publish_events:
            try:
                await self.flush_events()
                self.last_publish_error = None
            except Exception as error:
                self.last_publish_error = str(error)  # Durable pending_events remain for recovery.

    async def flush_events(self):
        count = 0
        for candidate in await self.stages():
            for _ in range(8):
                async with self.sessions() as db:
                    row = await db.get(JobStage, candidate.stage_id)
                    if not row.pending_events:
                        break
                    entries = list(row.pending_events)
                    cas = await db.execute(update(JobStage).where(JobStage.stage_id == row.stage_id,
                        JobStage.version == row.version).values(pending_events=[], version=row.version + 1)
                        .execution_options(synchronize_session=False))
                    if cas.rowcount != 1:
                        await db.rollback()
                        continue
                    for e in entries:
                        existing = await db.get(JobEvent, e["id"])
                        if existing is None:
                            db.add(JobEvent(id=e["id"], job_id=row.job_id, event_type=e["event_type"],
                                message=e["message"], details=e["details"],
                                created_at=datetime.fromisoformat(e["created_at"])))
                        elif existing.job_id != row.job_id or existing.event_type != e["event_type"]:
                            raise StageConflict("Outbox event identity conflict")
                    await db.commit()
                    count += len(entries)
                    break
        return count

    async def cancel_job(self, job_id):
        async with self.sessions() as db:
            job = await db.get(Job, job_id)
            if job is not None:
                job.status, job.finished_at = "cancelled", now()
            await db.commit()
        for candidate in await self.stages(job_id):
            for _ in range(8):
                async with self.sessions() as db:
                    row = await db.get(JobStage, candidate.stage_id)
                    if row.status in {"COMPLETED", "FAILED", "CANCELLED", "OUTCOME_UNKNOWN"}:
                        break
                    result = await db.execute(update(JobStage).where(JobStage.stage_id == row.stage_id,
                        JobStage.version == row.version).values(status="CANCELLED", claim_token=None,
                        claim_owner=None, claim_deadline=None, version=row.version + 1,
                        pending_events=list(row.pending_events) + [event(row, "stage.cancelled")])
                        .execution_options(synchronize_session=False))
                    if result.rowcount != 1:
                        await db.rollback()
                        continue
                    await self._refresh_job(db, job_id)
                    await db.commit()
                    break
            else:
                raise StageConflict("Cancellation CAS contention; job admission is already closed")
        await self._publish()

