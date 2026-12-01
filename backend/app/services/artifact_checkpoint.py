"""Bounded stage checkpoint files; not a second project/asset management system."""
import hashlib
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from app.managers.stage_queue import StageConflict, now


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class ArtifactCheckpoint:
    def __init__(self, root, queue, *, max_bytes=16 * 1024 * 1024):
        self.root = Path(root).absolute()
        self.queue = queue
        self.max_bytes = max_bytes

    def _directory(self, row):
        for value in (row.job_id, row.stage_id, row.execution_id):
            if not isinstance(value, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,100}", value):
                raise StageConflict("Unsafe checkpoint identity")
        path = self.root / row.job_id / row.stage_id / row.execution_id
        return self._safe(path)

    def _safe(self, path):
        path = Path(path).absolute()
        if not path.is_relative_to(self.root) or not path.resolve().is_relative_to(self.root.resolve()):
            raise StageConflict("Checkpoint path escaped root")
        current = path
        while current != self.root.parent:
            if current.is_symlink():
                raise StageConflict("Checkpoint symlink refused")
            if current == self.root:
                break
            current = current.parent
        return path

    def _atomic(self, path, raw):
        self._safe(path)
        if path.exists():
            if path.read_bytes() != raw:
                raise StageConflict("Immutable checkpoint collision")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self._safe(path)
        temp = path.with_name(".pending-" + uuid4().hex)
        with temp.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if sha(temp.read_bytes()) != sha(raw):
            raise StageConflict("Temporary checkpoint checksum failed")
        os.replace(temp, path)
        if os.name != "nt":
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    async def save(self, claim, payload, *, lease=None, parameters=None, release_confirmation=None):
        async def authority():
            return await self.queue.assert_released_claim(claim,release_confirmation) if release_confirmation is not None else await self.queue.assert_claim(claim,lease=lease)
        row = await authority()
        directory = self._directory(row)
        level=self.queue.evidence_level
        raw = canonical({"evidence_level": level, "stage_type": row.stage_type, "result": payload})
        if len(raw) > self.max_bytes:
            raise StageConflict("Checkpoint output too large")
        manifest_path = directory / "manifest.json"
        if manifest_path.exists():
            saved = self.load(row)
            if saved["artifacts"][0]["sha256"] != sha(raw):
                raise StageConflict("Different output for existing execution")
            return saved
        identity = str(uuid4())
        path = directory / (identity + ".json")
        self._atomic(path, raw)
        record = {"artifact_id": identity, "job_id": row.job_id, "stage_id": row.stage_id,
            "artifact_type": row.stage_type + "_" + level,
            "path": path.relative_to(self.root).as_posix(), "sha256": sha(raw), "size_bytes": len(raw),
            "mime_type": "application/json", "generated_at": now().isoformat(),
            "validation_status": level, "generation_parameters": parameters or {},
            "execution_id": row.execution_id}
        manifest = {"schema_version": 1, "evidence_level": level,
            "binding": {"job_id": row.job_id, "stage_id": row.stage_id, "execution_id": row.execution_id,
                "attempt": row.attempt, "claim_token": row.claim_token, "input_artifacts": row.input_artifacts,
                "lease_epoch": row.lease_epoch, "model_operation_id": row.model_operation_id},
            "artifacts": [record]}
        manifest["manifest_sha256"] = sha(canonical(manifest))
        # Revalidate both fences before publishing the durable receipt.
        await authority()
        self._atomic(manifest_path, canonical(manifest))
        return self.verify(row, manifest)

    def verify(self, row, manifest):
        if not isinstance(manifest, dict):
            raise StageConflict("Checkpoint manifest missing")
        core = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
        if manifest.get("schema_version") != 1 or sha(canonical(core)) != manifest.get("manifest_sha256"):
            raise StageConflict("Checkpoint manifest SHA256 mismatch")
        self.queue._manifest_binding(row, manifest)
        directory = self._directory(row)
        if not manifest.get("artifacts"):
            raise StageConflict("Checkpoint has no files")
        seen = set()
        for record in manifest["artifacts"]:
            path = self._safe(self.root / record["path"])
            if (path.parent != directory or record["artifact_id"] in seen
                    or record["job_id"] != row.job_id or record["stage_id"] != row.stage_id
                    or record["execution_id"] != row.execution_id
                    or record["validation_status"] != self.queue.evidence_level
                    or record["mime_type"] != "application/json"):
                raise StageConflict("Checkpoint artifact identity invalid")
            seen.add(record["artifact_id"])
            if not path.is_file() or path.stat().st_size > self.max_bytes:
                raise StageConflict("Checkpoint file missing/oversized")
            data = path.read_bytes()
            if type(record["size_bytes"]) is not int or len(data) != record["size_bytes"] or sha(data) != record["sha256"]:
                raise StageConflict("Artifact SHA256/size mismatch")
            if json.loads(data).get("evidence_level") != self.queue.evidence_level:
                raise StageConflict("Unclassified fixture output")
        return manifest

    def load(self, row):
        path = self._directory(row) / "manifest.json"
        if not path.exists():
            return None
        self._safe(path)
        if path.stat().st_size > self.max_bytes:
            raise StageConflict("Checkpoint manifest oversized")
        def pairs(items):
            result = {}
            for k, v in items:
                if k in result:
                    raise StageConflict("Duplicate checkpoint JSON key")
                result[k] = v
            return result
        return self.verify(row, json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs))

    async def verify_inputs(self, row):
        from app.models.job_stage import StageArtifact, JobStage
        async with self.queue.sessions() as db:
            for artifact_id in row.input_artifacts:
                record = await db.get(StageArtifact, artifact_id)
                if record is None or record.job_id != row.job_id:
                    raise StageConflict("Input artifact record missing")
                parent = await db.get(JobStage, record.stage_id)
                if parent.stage_id not in row.dependencies or parent.status != "COMPLETED":
                    raise StageConflict("Input artifact dependency mismatch")
                saved = await self.verify_committed(parent)
                if artifact_id not in parent.output_artifacts:
                    raise StageConflict("Input checkpoint changed")

    async def verify_committed(self, row):
        from app.models.job_stage import StageArtifact
        from app.services.resident_handoff import KEY, artifact_manifest, validate_record
        saved = self.load(row)
        if KEY in (row.checkpoint or {}):
            try:
                validate_record(row.checkpoint[KEY], row)
            except (ValueError, TypeError) as error:
                raise StageConflict('Invalid retained checkpoint') from error
        if saved is None or saved != artifact_manifest(row.checkpoint) or row.output_artifacts != [a["artifact_id"] for a in saved["artifacts"]]:
            raise StageConflict("Committed checkpoint missing/changed")
        async with self.queue.sessions() as db:
            for artifact in saved["artifacts"]:
                record = await db.get(StageArtifact, artifact["artifact_id"])
                if record is None or any(getattr(record, k) != v for k, v in artifact.items()):
                    raise StageConflict("Committed artifact database record invalid")
        return saved

