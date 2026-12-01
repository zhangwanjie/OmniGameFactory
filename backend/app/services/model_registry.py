"""Host-owned, immutable candidate bundles. No paths are executed or models loaded."""
from dataclasses import dataclass
import re
from types import MappingProxyType

GROUP = "dgx_large_model"
GIB = 1024 ** 3
FLOOR = 4 * GIB


@dataclass(frozen=True)
class MemoryProfile:
    validation_level: str = "unverified"
    peak_additional_bytes: int | None = None
    reserve_bytes: int = FLOOR
    uncertainty_bytes: int | None = None
    evidence_ref: str | None = None
    basis: str = "unverified"


@dataclass(frozen=True)
class ModelComponent:
    component_key: str
    role: str
    artifact_name: str
    sha256: str | None
    quantization: str


@dataclass(frozen=True)
class WorkflowSpec:
    artifact_name: str
    settings: tuple[tuple[str, str | int], ...]


@dataclass(frozen=True)
class ModelSpec:
    model_key: str
    display_name: str
    bundle_version: str
    components: tuple[ModelComponent, ...]
    enabled: bool
    validation_level: str
    memory_profile: MemoryProfile
    exclusive_group: str = GROUP
    max_inflight: int = 1
    workflow: WorkflowSpec | None = None

    def __post_init__(self):
        if not self.model_key or not self.components or type(self.enabled) is not bool:
            raise ValueError("Invalid host model specification")
        if self.exclusive_group != GROUP or type(self.max_inflight) is not int or self.max_inflight != 1:
            raise ValueError("V1.2-A supports only the single host exclusive group")
        if type(self.components) is not tuple or len({c.component_key for c in self.components}) != len(self.components):
            raise ValueError("Components must be immutable and unique")
        for component in self.components:
            if component.sha256 is not None and not re.fullmatch("[0-9a-f]{64}", component.sha256):
                raise ValueError("Invalid component SHA256")


class ModelRegistry:
    def __init__(self, specs=()):
        self._models = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec):
        if not isinstance(spec, ModelSpec):
            raise TypeError("Host ModelSpec required")
        if spec.model_key in self._models:
            raise ValueError("Model already registered")
        self._models[spec.model_key] = spec

    def get(self, model_key):
        if model_key not in self._models or not self._models[model_key].enabled:
            raise ValueError("Model disabled/unconfigured: " + str(model_key))
        return self._models[model_key]

    @property
    def models(self):
        return MappingProxyType(dict(self._models))


def candidate_registry():
    """Recorded candidates, NOT validated lifecycle memory profiles; TTS is absent."""
    qwen = ModelSpec(
        "qwen_coder_16k", "Qwen3-Coder 16K", "recorded-16k-candidate-1",
        (ModelComponent("coder", "agent_llm", "Qwen3-Coder-30B-A3B-Instruct-FP8",
                        None, "FP8"),),
        True, "service_observed", MemoryProfile(),
        workflow=WorkflowSpec("host-qwen-16k", (("max_model_len", 16384),)),
    )
    zimage = ModelSpec(
        "zimage_turbo", "Z-Image-Turbo", "recorded-m3a-candidate-1",
        (ModelComponent("dit", "diffusion", "z_image_turbo_bf16.safetensors",
          "2407613050b809ffdff18a4ac99af83ea6b95443ecebdf80e064a79c825574a6", "BF16"),
         ModelComponent("text_encoder", "text_encoder", "qwen_3_4b.safetensors",
          "6c671498573ac2f7a5501502ccce8d2b08ea6ca2f661c458e708f36b36edfc5a", "BF16"),
         ModelComponent("vae", "image_vae", "ae.safetensors",
          "afc8e28272cd15db3919bacdb6918ce9c1ed22e96cb12c4d5ed0fba823529e38", "recorded")),
        True, "image_probe_observed", MemoryProfile(),
        workflow=WorkflowSpec("recorded-zimage-api-graph", (("batch", 1), ("steps", 9))),
    )
    h3 = ModelSpec(
        "h3_ref2va_int8", "MiniMax H3 Ref2VA INT8 bundle", "recorded-m3b-candidate-1",
        (ModelComponent("dit", "diffusion", "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
          "9255f52b6677845ad238f20dfaafa94727053694127ab7f255c048f0f9365779", "INT8 ConvRot"),
         ModelComponent("qwen3vl", "h3_internal_text_vision_encoder", "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
          "35a88d51044231fe332301d7a62aa81e3f2cba62febeb446e2c1e3e0ef76f2c6", "NVFP4/AWQ"),
         ModelComponent("video_vae", "video_vae", "minimax_h3_video_vae_fp16.safetensors",
          "7c1f131492e7eddacaac9069a61b81bdd39de5cc96561e677c5eab1cdce5e522", "FP16"),
         ModelComponent("audio_vae", "audio_vae", "minimax_h3_audio_vae_fp32.safetensors",
          "8e505d95dd1561d47abd43d4238fd40d9bb1ae9e147ed0a4cba778d76ae4db48", "FP32"),
         ModelComponent("turbo_lora", "lora", "minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors",
          "5b9ab5ade15d0775676d01a907268a69a1468dc6033b3b0d3ded5502f3ebb84c", "BF16")),
        True, "failed_probe_observed", MemoryProfile(),
        workflow=WorkflowSpec("recorded-h3-ref2va-16-node-probe",
            (("width", 320), ("height", 320), ("frames", 22), ("fps", 24),
             ("steps", 4), ("batch", 1), ("seed", 2026111901))),
    )
    return ModelRegistry((qwen, zimage, h3))

