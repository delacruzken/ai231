"""Configuration loading for ME3. Secrets live in the environment; settings in YAML."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("me3.config")


def _detect_root() -> Path:
    """Project root: source tree, ME3_ROOT, or cwd — not site-packages after a plain pip install."""
    here = Path(__file__).resolve()
    # Editable / source: <root>/src/me3/config.py
    if here.parents[1].name == "src":
        return here.parents[2]
    env = (os.environ.get("ME3_ROOT") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    cwd = Path.cwd().resolve()
    if (cwd / "config" / "settings.yaml").is_file() or (cwd / "config" / "settings.example.yaml").is_file():
        return cwd
    # Installed wheel with no ME3_ROOT: still prefer cwd for data/models paths.
    return cwd


ROOT = _detect_root()
DEFAULT_SETTINGS_PATH = ROOT / "config" / "settings.example.yaml"


class PathsConfig(BaseModel):
    data_dir: str = "data"
    artifacts_dir: str = "artifacts"
    workspaces_dir: str = "workspaces"
    logs_dir: str = "logs"
    models_dir: str = "models"
    fd_benchmark_dir: str = "../fd-benchmark"


class AudioConfig(BaseModel):
    input_sample_rate: int = 16000
    input_channels: int = 1
    output_sample_rate: int = 22050
    output_channels: int = 1
    pcm_format: str = "pcm_f32le"
    input_device: int | None = None
    output_device: int | None = None
    input_device_hint: str = ""
    output_device_hint: str = ""
    capture_blocksize: int = 1024
    playback_blocksize: int = 1024
    capture_queue_max: int = 64
    # Soft AGC on the ASR feed only (VAD/barge-in keep raw levels).
    agc_enabled: bool = True
    agc_target_rms: float = 0.10
    agc_max_gain: float = 12.0
    agc_min_rms: float = 0.001


class SessionConfig(BaseModel):
    # End-of-turn silence (ms). Incomplete / open questions wait longer to avoid mid-phrase cuts.
    silence_normal_ms: int = 700
    silence_incomplete_ms: int = 1800
    silence_clarification_ms: int = 2600
    # After TTS, ignore mic briefly so speaker→mic echo is not transcribed.
    echo_hangover_ms: int = 500
    # When True, do not feed ASR while bot audio is playing (software AEC gate).
    # Sustained louder speech still barge-in via VAD (see barge_in_*).
    gate_asr_while_speaking: bool = True
    # Barge-in: require real mic energy (not silence-boosted VAD). Soft-pause TTS
    # first; only cancel the LLM turn after confirm_ms of sustained speech.
    barge_in_vad_threshold: float = 0.40
    barge_in_pause_ms: int = 280
    barge_in_confirm_ms: int = 900
    barge_in_hangover_ms: int = 200
    # After soft-pause, allow this much quiet before abandoning (ASR catch-up).
    barge_in_abandon_ms: int = 900
    # After an abandoned soft-pause, ignore new barge energy briefly (echo thrash).
    barge_in_cooldown_ms: int = 800
    # Onset audio kept when seeding barge ASR (drop earlier TTS→mic bleed).
    barge_in_seed_keep_s: float = 0.18
    # Mic RMS must exceed echo EMA * ratio (and absolute floor) to count as barge.
    barge_in_energy_ratio: float = 2.0
    barge_in_energy_floor: float = 0.018
    # Always treat this RMS as barge energy (speakerphone shout escape hatch).
    barge_in_shout_rms: float = 0.055
    # Cap echo EMA so M1A playback cannot push ratio*EMA above reachable speech.
    barge_in_echo_ema_cap: float = 0.024
    # Deprecated alias — prefer barge_in_confirm_ms.
    barge_in_hold_ms: int = 900
    ack_delay_ms: int = 700
    backchannel_enabled: bool = False
    backchannel_cooldown_ms: int = 10000
    overlap_yield_ms: int = 900
    discard_while_off: bool = True
    force_mock_llm: bool = False
    max_context_turns: int = 12
    timezone: str = "Asia/Manila"
    locale: str = "en_PH"


class ModelsConfig(BaseModel):
    asr: str = "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06"
    tts: str = "en_US-lessac-medium"
    vad: str = "silero-vad"
    llm: str = "claude-haiku-4-5"
    # OpenCode serve default (provider/model). Used when ME3 starts a coding job.
    opencode: str = "anthropic/claude-haiku-4-5"
    asr_threads: int = 2
    tts_threads: int = 1
    vad_threads: int = 1
    # Empty = sherpa auto-detect (required for Kroko Zipformer2).
    asr_model_type: str = ""


class SpeechConfig(BaseModel):
    asr_queue_max: int = 64
    tts_queue_max: int = 32
    asr_host: str = "127.0.0.1"
    asr_port: int = 8765
    tts_host: str = "127.0.0.1"
    tts_port: int = 8766
    vad_threshold: float = 0.5
    vad_window: int = 512
    asr_decoding_method: str = "modified_beam_search"
    asr_max_active_paths: int = 4
    # Sherpa endpoint trailing-silence (seconds). Longer = fewer mid-utterance finals.
    asr_endpoint_rule1_trailing_silence: float = 2.8
    asr_endpoint_rule2_trailing_silence: float = 1.8
    asr_endpoint_rule3_min_utterance_length: float = 20.0


class UiConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8780
    require_token: bool = True


class McpEndpointConfig(BaseModel):
    transport: str = "stdio"


class McpConfig(BaseModel):
    asr: McpEndpointConfig = Field(default_factory=McpEndpointConfig)
    tts: McpEndpointConfig = Field(default_factory=McpEndpointConfig)
    tasks: McpEndpointConfig = Field(default_factory=McpEndpointConfig)
    delegation: McpEndpointConfig = Field(default_factory=McpEndpointConfig)


class PendingConfig(BaseModel):
    """Flags that remain true until the corresponding setting is provisioned."""

    anthropic_api_key: bool = True
    tavily_api_key: bool = True
    github_pat: bool = True
    owner_public_profile: bool = True
    m1a_device_path: bool = True
    execution_permissions: bool = True
    opencode_server: bool = True


class DocumentsConfig(BaseModel):
    """MEX4 document set limits. Zip ingest is untrusted input: every cap is enforced."""

    # Sized for a check-day zip of about 1 GB of mixed documents.
    max_upload_mb: int = 3072
    max_members: int = 50000
    max_member_mb: int = 200
    max_uncompressed_mb: int = 8192
    max_compression_ratio: int = 200
    max_chunks: int = 1_500_000
    chunk_chars: int = 900
    search_results: int = 5
    # Parallel extraction: worker processes (0 = cpu count - 1, at least 1). Sets with fewer
    # members than parallel_min_members are extracted inline (process start costs ~1 s).
    workers: int = 0
    parallel_min_members: int = 40
    max_file_seconds: float = 90.0
    max_file_chars: int = 40_000_000
    # Zips placed here can be loaded with POST /api/documents/import (no upload needed).
    import_dir: str = "workspaces/documents/incoming"
    # Images / figures: OCR sparse PDF pages + OOXML media; captions via vision when configured.
    # Backends are optional — without rapidocr/tesseract/anthropic/pypdfium2, text-only extract remains.
    media_enabled: bool = True
    media_ocr: bool = True
    media_caption: bool = True
    # Prefer Anthropic vision for figure/OCR ingest (local rapidocr/tesseract remain optional).
    media_ocr_backend: str = "anthropic"  # anthropic | auto | rapidocr | tesseract | off
    media_caption_backend: str = "anthropic"  # anthropic | auto | off
    media_min_page_chars: int = 40
    media_max_images_per_file: int = 40
    # Keep vision uploads small: large PNGs dominate Anthropic latency/cost.
    media_max_image_bytes: int = 1_200_000
    media_max_side_px: int = 1024
    # Parallel Anthropic/local vision calls within one file (1 = sequential).
    media_vision_concurrency: int = 3


class AppConfig(BaseModel):
    paths: PathsConfig = Field(default_factory=PathsConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    session: SessionConfig = Field(default_factory=SessionConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    speech: SpeechConfig = Field(default_factory=SpeechConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    pending: PendingConfig = Field(default_factory=PendingConfig)
    documents: DocumentsConfig = Field(default_factory=DocumentsConfig)


class EnvSecrets(BaseSettings):
    """Environment-backed secrets. Empty means pending / not provisioned."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    anthropic_api_key: str = ""
    tavily_api_key: str = ""
    github_pat: str = ""
    github_owner: str = ""
    github_repo: str = ""
    github_branch: str = "main"
    github_site_root: str = "docs"
    github_pages_url: str = ""
    fdbench_url: str = ""
    me3_ui_token: str = ""
    # OpenCode local server (Phase 6) — not a cloud API key
    opencode_url: str = "http://127.0.0.1:4096"
    opencode_server_username: str = "opencode"
    opencode_server_password: str = ""
    # Alias for OpenCode v2 (`OPENCODE_PASSWORD`); prefer this when set.
    opencode_password: str = ""
    opencode_force_mock: bool = False

    def resolved_opencode_password(self) -> str:
        """Password for Basic auth (username is always ``opencode`` on v2)."""
        return (self.opencode_password or self.opencode_server_password or "").strip()


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"settings file not found: {path}")
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"settings must be a mapping: {path}")
    return data


def settings_path() -> Path:
    override = os.environ.get("ME3_SETTINGS")
    if override:
        return Path(override).expanduser().resolve()
    local = ROOT / "config" / "settings.yaml"
    if local.is_file():
        return local
    example = ROOT / "config" / "settings.example.yaml"
    if example.is_file():
        return example
    # Last try: repo-relative from cwd even if ROOT was set oddly.
    for candidate in (
        Path.cwd() / "config" / "settings.yaml",
        Path.cwd() / "config" / "settings.example.yaml",
    ):
        if candidate.is_file():
            return candidate
    return DEFAULT_SETTINGS_PATH


def load_config(path: Path | None = None) -> AppConfig:
    cfg_path = path or settings_path()
    if not cfg_path.is_file():
        logger.warning(
            "settings file not found at %s — using defaults "
            "(run from the voice-agent repo, or set ME3_SETTINGS / ME3_ROOT; prefer pip install -e .)",
            cfg_path,
        )
        return AppConfig()
    return AppConfig.model_validate(_load_yaml(cfg_path))


def load_secrets() -> EnvSecrets:
    return EnvSecrets()


def require_secret(name: str, value: str) -> str:
    if not value.strip():
        raise RuntimeError(
            f"{name} is not set. Copy .env.example to .env and provision credentials "
            "before enabling this feature (see pending flags in settings)."
        )
    return value


def resolve_path(relative: str, root: Path | None = None) -> Path:
    base = root or ROOT
    p = Path(relative)
    return p if p.is_absolute() else (base / p).resolve()


def models_dir(cfg: AppConfig | None = None) -> Path:
    cfg = cfg or load_config()
    return resolve_path(cfg.paths.models_dir)
