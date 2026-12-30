#!/usr/bin/env python3
"""
小宇宙播客 → 带时间戳的 Markdown 文字稿

用法:
    python transcribe.py <小宇宙链接> [选项]

默认使用必剪云端识别。选用本地识别或本地接替时需要 faster-whisper。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import difflib

try:
    import jieba
    _JIEBA_AVAILABLE = True
except ImportError:
    jieba = None  # type: ignore[assignment]
    _JIEBA_AVAILABLE = False
import hashlib
import hmac
import http.client
import html as html_lib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path
import xml.etree.ElementTree as ET

BCUT_API_BASE_URL = "https://member.bilibili.com/x/bcut/rubick-interface"
BCUT_API_REQ_UPLOAD = BCUT_API_BASE_URL + "/resource/create"
BCUT_API_COMMIT_UPLOAD = BCUT_API_BASE_URL + "/resource/create/complete"
BCUT_API_CREATE_TASK = BCUT_API_BASE_URL + "/task"
BCUT_API_QUERY_RESULT = BCUT_API_BASE_URL + "/task/result"
BCUT_MODEL_ID = "8"
JIANYING_SIGN_URL = "https://asrtools-update.bkfeng.top/sign"
JIANYING_API_BASE_URL = "https://lv-pc-api-sinfonlinec.ulikecam.com"
ASR_PROVIDERS = ("bcut", "jianying", "local")
DEFAULT_ASR_PROVIDER = "bcut"
DEFAULT_WHISPER_MODEL = "small"
DEFAULT_SEGMENT_SECONDS = 30
DEFAULT_FREE_ASR_CHUNK_MINUTES = 10
DEFAULT_FREE_ASR_OVERLAP_SECONDS = 10
DEFAULT_FREE_ASR_WORKERS = 1
DEFAULT_LONG_AUDIO_THRESHOLD_MINUTES = 240
DEFAULT_LONG_AUDIO_PARTS = 2
DEFAULT_LONG_AUDIO_PART_MINUTES = 90
DEFAULT_LONG_AUDIO_OVERLAP_SECONDS = 30
AUDIO_BITRATE = "64k"
SUMMARY_MODES = ("brief", "deep", "product", "investment", "obsidian")

CONFIG_TEMPLATE = {
    "asr_provider": DEFAULT_ASR_PROVIDER,
    "fallback_local": False,
    "whisper_model": DEFAULT_WHISPER_MODEL,
    "whisper_language": None,
    "segment_seconds": DEFAULT_SEGMENT_SECONDS,
    "free_asr_chunk_minutes": DEFAULT_FREE_ASR_CHUNK_MINUTES,
    "free_asr_overlap_seconds": DEFAULT_FREE_ASR_OVERLAP_SECONDS,
    "free_asr_workers": DEFAULT_FREE_ASR_WORKERS,
    "long_audio_threshold_minutes": DEFAULT_LONG_AUDIO_THRESHOLD_MINUTES,
    "long_audio_parts": DEFAULT_LONG_AUDIO_PARTS,
    "long_audio_part_minutes": DEFAULT_LONG_AUDIO_PART_MINUTES,
    "long_audio_overlap_seconds": DEFAULT_LONG_AUDIO_OVERLAP_SECONDS,
    "audio_bitrate": AUDIO_BITRATE,
    "output": None,
    "keep_audio": False,
    "library_dir": "podcast_library",
}

TERM_REPLACEMENTS = [
    ("co定", "coding"),
    ("扣定", "coding"),
    ("口顶", "coding"),
    ("code定", "coding"),
    ("codeing", "coding"),
    ("coded人", "coding agent"),
    ("Aent", "Agent"),
    ("agentent", "agent"),
    ("git up", "GitHub"),
    ("ge upub", "GitHub"),
    ("chGP", "ChatGPT"),
    ("versel", "Vercel"),
    ("poli market", "Polymarket"),
    ("po market", "Polymarket"),
    ("pomarket", "Polymarket"),
    ("web three", "Web3"),
    ("cryto", "crypto"),
    ("me coin", "meme coin"),
]

# ============================================================
# 工具函数
# ============================================================

def log(msg: str, *, end: str = "\n") -> None:
    """打印到 stderr,避免污染 stdout (脚本可能被管道调用)"""
    print(msg, file=sys.stderr, end=end, flush=True)

def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    """运行外部命令,失败时抛出带详细信息的异常"""
    result = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    if result.returncode != 0:
        raise RuntimeError(
            f"命令失败: {' '.join(cmd[:3])}...\n"
            f"stderr: {result.stderr[:500]}"
        )
    return result

def format_timestamp(seconds: float) -> str:
    """秒数 → MM:SS 或 HH:MM:SS"""
    total = int(seconds)
    h, remainder = divmod(total, 3600)
    m, s = divmod(remainder, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"

def sanitize_filename(name: str) -> str:
    """把标题里的非法文件名字符替换掉"""
    name = re.sub(r'[\\/:*?"<>|]', "_", name)
    name = name.strip().strip(".")
    return name[:100] or "podcast"

@dataclass(frozen=True)
class Settings:
    asr_provider: str
    segment_seconds: int
    free_asr_chunk_minutes: int
    free_asr_overlap_seconds: int
    free_asr_workers: int
    long_audio_threshold_minutes: int
    long_audio_parts: int
    long_audio_part_minutes: int
    long_audio_overlap_seconds: int
    output: str | None
    keep_audio: bool
    audio_bitrate: str
    fallback_local: bool = False
    whisper_model: str = DEFAULT_WHISPER_MODEL
    whisper_language: str | None = None

@dataclass(frozen=True)
class Chapter:
    start: float
    end: float
    title: str

@dataclass(frozen=True)
class TranscribeResult:
    meta: "EpisodeMeta"
    output_path: Path
    output_paths: tuple[Path, ...]
    duration: float
    segments: list[tuple[float, float, str]]
    transcript_text: str
    model: str

def default_config_candidates() -> list[Path]:
    """配置文件默认从当前目录和脚本目录查找。"""
    candidates = [
        Path.cwd() / "config.json",
        Path(__file__).resolve().with_name("config.json"),
    ]
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique

def load_config(path: str | None) -> tuple[dict, Path | None]:
    """读取 JSON 配置文件；未提供且默认路径不存在时返回空配置。"""
    if path:
        config_path = Path(path).expanduser()
        if not config_path.exists():
            raise FileNotFoundError(f"配置文件不存在: {config_path}")
        candidates = [config_path]
    else:
        candidates = default_config_candidates()

    for candidate in candidates:
        if not candidate.exists():
            continue
        try:
            data = json.loads(candidate.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as e:
            raise ValueError(f"配置文件 JSON 格式错误: {candidate} ({e})") from None
        if not isinstance(data, dict):
            raise ValueError(f"配置文件顶层必须是 JSON object: {candidate}")
        return data, candidate

    return {}, None

def config_get(config: dict, *names: str, default=None):
    for name in names:
        value = config.get(name)
        if value is not None and value != "":
            return value
    return default

def config_output_path(path: str | None) -> Path:
    """--init 的目标配置路径；不传时写到当前目录。"""
    return Path(path).expanduser() if path else Path.cwd() / "config.json"

def init_config(path: str | None, *, force: bool = False) -> int:
    """按默认值生成 config.json。"""
    output = config_output_path(path)
    if output.exists() and not force:
        log(f"⚠️  配置文件已存在: {output.resolve()}")
        log("   如需覆盖,请加 --force")
        return 1

    data = dict(CONFIG_TEMPLATE)

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    log(f"✅ 已生成配置: {output.resolve()}")
    return 0

def to_int(value, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"配置项 {name} 必须是整数: {value!r}") from None

def to_bool(value, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "y", "on"}:
            return True
        if lowered in {"0", "false", "no", "n", "off"}:
            return False
    raise ValueError(f"配置项 {name} 必须是布尔值: {value!r}")

def normalize_asr_provider(value: str | None) -> str:
    provider = (value or DEFAULT_ASR_PROVIDER).strip().lower()
    aliases = {
        "bijian": "bcut",
        "b-cut": "bcut",
        "bilibili": "bcut",
        "capcut": "jianying",
        "jian-ying": "jianying",
    }
    provider = aliases.get(provider, provider)
    if provider not in ASR_PROVIDERS:
        raise ValueError(f"asr_provider 必须是 {', '.join(ASR_PROVIDERS)} 之一: {value!r}")
    return provider

def build_settings(args: argparse.Namespace, config: dict) -> Settings:
    """命令行参数优先，其次配置文件，最后内置默认值。"""
    asr_provider = normalize_asr_provider(
        getattr(args, "asr_provider", None) or config_get(config, "asr_provider", "asr", default=DEFAULT_ASR_PROVIDER)
    )
    fallback_local = getattr(args, "fallback_local", None)
    if fallback_local is None:
        fallback_local = to_bool(config_get(config, "fallback_local", default=False), "fallback_local")
    if getattr(args, "fallback_local", None) and asr_provider != "bcut":
        raise ValueError("--fallback-local 仅适用于必剪 (bcut)")
    model = getattr(args, "whisper_model", None) or config_get(config, "whisper_model", default=DEFAULT_WHISPER_MODEL)
    if not isinstance(model, str) or not model.strip():
        raise ValueError("whisper_model 应为模型名或模型目录")
    language = getattr(args, "whisper_language", None) or config_get(config, "whisper_language")
    if language is not None:
        if not isinstance(language, str) or not re.fullmatch(r"[a-z]{2,3}|auto", language):
            raise ValueError("whisper_language 应为 zh、en 等语言代码或 auto")
        if language == "auto":
            language = None
    segment_seconds = (
        args.segment_seconds
        if args.segment_seconds is not None
        else to_int(config_get(config, "segment_seconds", default=DEFAULT_SEGMENT_SECONDS), "segment_seconds")
    )
    free_asr_chunk_minutes = (
        args.free_asr_chunk_minutes
        if getattr(args, "free_asr_chunk_minutes", None) is not None
        else to_int(
            config_get(config, "free_asr_chunk_minutes", default=DEFAULT_FREE_ASR_CHUNK_MINUTES),
            "free_asr_chunk_minutes",
        )
    )
    free_asr_overlap_seconds = (
        args.free_asr_overlap_seconds
        if getattr(args, "free_asr_overlap_seconds", None) is not None
        else to_int(
            config_get(config, "free_asr_overlap_seconds", default=DEFAULT_FREE_ASR_OVERLAP_SECONDS),
            "free_asr_overlap_seconds",
        )
    )
    free_asr_workers = (
        args.free_asr_workers
        if getattr(args, "free_asr_workers", None) is not None
        else to_int(config_get(config, "free_asr_workers", default=DEFAULT_FREE_ASR_WORKERS), "free_asr_workers")
    )
    long_audio_threshold_minutes = (
        args.long_audio_threshold_minutes
        if getattr(args, "long_audio_threshold_minutes", None) is not None
        else to_int(
            config_get(config, "long_audio_threshold_minutes", default=DEFAULT_LONG_AUDIO_THRESHOLD_MINUTES),
            "long_audio_threshold_minutes",
        )
    )
    long_audio_parts = (
        args.long_audio_parts
        if getattr(args, "long_audio_parts", None) is not None
        else to_int(
            config_get(config, "long_audio_parts", default=DEFAULT_LONG_AUDIO_PARTS),
            "long_audio_parts",
        )
    )
    long_audio_part_minutes = (
        args.long_audio_part_minutes
        if getattr(args, "long_audio_part_minutes", None) is not None
        else to_int(
            config_get(config, "long_audio_part_minutes", default=DEFAULT_LONG_AUDIO_PART_MINUTES),
            "long_audio_part_minutes",
        )
    )
    long_audio_overlap_seconds = (
        args.long_audio_overlap_seconds
        if getattr(args, "long_audio_overlap_seconds", None) is not None
        else to_int(
            config_get(config, "long_audio_overlap_seconds", default=DEFAULT_LONG_AUDIO_OVERLAP_SECONDS),
            "long_audio_overlap_seconds",
        )
    )
    keep_audio = (
        args.keep_audio
        if args.keep_audio is not None
        else to_bool(config_get(config, "keep_audio", default=False), "keep_audio")
    )
    if segment_seconds <= 0:
        raise ValueError("segment_seconds 必须大于 0")
    if free_asr_chunk_minutes <= 0:
        raise ValueError("free_asr_chunk_minutes 必须大于 0")
    if free_asr_overlap_seconds < 0:
        raise ValueError("free_asr_overlap_seconds 不能小于 0")
    if free_asr_workers <= 0:
        raise ValueError("free_asr_workers 必须大于 0")
    if free_asr_overlap_seconds >= free_asr_chunk_minutes * 60:
        raise ValueError("free_asr_overlap_seconds 必须小于 free_asr_chunk_minutes 对应秒数")

    if long_audio_threshold_minutes < 0:
        raise ValueError("long_audio_threshold_minutes must be >= 0")
    if long_audio_parts < 0:
        raise ValueError("long_audio_parts must be >= 0")
    if long_audio_part_minutes < 0:
        raise ValueError("long_audio_part_minutes must be >= 0")
    if long_audio_overlap_seconds < 0:
        raise ValueError("long_audio_overlap_seconds must be >= 0")
    if long_audio_part_minutes > 0 and long_audio_overlap_seconds >= long_audio_part_minutes * 60:
        raise ValueError("long_audio_overlap_seconds must be smaller than long_audio_part_minutes")

    return Settings(
        asr_provider=asr_provider,
        fallback_local=fallback_local and asr_provider == "bcut",
        whisper_model=model.strip(),
        whisper_language=language,
        segment_seconds=segment_seconds,
        free_asr_chunk_minutes=free_asr_chunk_minutes,
        free_asr_overlap_seconds=free_asr_overlap_seconds,
        free_asr_workers=free_asr_workers,
        long_audio_threshold_minutes=long_audio_threshold_minutes,
        long_audio_parts=long_audio_parts,
        long_audio_part_minutes=long_audio_part_minutes,
        long_audio_overlap_seconds=long_audio_overlap_seconds,
        output=args.output if args.output is not None else config_get(config, "output", default=None),
        keep_audio=keep_audio,
        audio_bitrate=args.audio_bitrate or config_get(config, "audio_bitrate", default=AUDIO_BITRATE),
    )

# ============================================================
# Step 1: 解析小宇宙页面
# ============================================================

XYZ_EPISODE_RE = re.compile(
    r"https?://(?:www\.)?xiaoyuzhoufm\.com/episode/[a-f0-9]+/?(?:[?#].*)?", re.IGNORECASE
)

def fetch_page(url: str) -> str:
    """抓取小宇宙 episode 页面 HTML"""
    if not XYZ_EPISODE_RE.fullmatch(url):
        raise ValueError(
            f"链接不是 episode 页面: {url}\n"
            "正确格式: https://www.xiaoyuzhoufm.com/episode/<id>"
        )
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="ignore")

@dataclass
class EpisodeMeta:
    title: str
    audio_url: str
    podcast: str | None = None

def parse_episode(html: str) -> EpisodeMeta:
    """从页面 HTML 提取标题和音频 URL"""
    audio_match = re.search(
        r'https://media\.xyzcdn\.net/[^"\'\s<>?]+\.(?:m4a|mp3)(?:\?[^"\'\s<>]*)?',
        html,
    )
    if not audio_match:
        raise RuntimeError(
            "无法从页面提取音频 URL。可能页面结构变了,"
            "或者你给的链接不是 episode 页(比如是 podcast 主页)。"
        )
    audio_url = html_lib.unescape(audio_match.group(0))

    title = None
    og = re.search(
        r'<meta\s+property=["\']og:title["\']\s+content=["\']([^"\']+)["\']',
        html,
    )
    if og:
        title = og.group(1)
    if not title:
        t = re.search(r"<title>([^<]+)</title>", html)
        if t:
            title = t.group(1).split("|")[0].strip()
    if not title:
        title = "未命名播客"

    podcast = None
    site = re.search(
        r'<meta\s+property=["\']og:site_name["\']\s+content=["\']([^"\']+)["\']',
        html,
    )
    if site:
        podcast = site.group(1)

    return EpisodeMeta(
        title=html_lib.unescape(title.strip()),
        audio_url=audio_url,
        podcast=html_lib.unescape(podcast) if podcast else None,
    )

# ============================================================
# Step 1.5: 启动前自检
# ============================================================

def check_command(command: str) -> str | None:
    path = shutil.which(command)
    if not path:
        return f"未找到 {command}; 请先安装 ffmpeg,并确保 {command} 在 PATH 中。"
    try:
        run([command, "-version"])
    except Exception as e:
        return f"{command} 无法运行: {e}"
    return None

def run_preflight(
    settings: Settings,
    config_path: Path | None,
    url: str | None,
    summary_mode: str | None = None,
) -> EpisodeMeta | None:
    log("🧪 启动前自检...")
    errors: list[str] = []
    meta: EpisodeMeta | None = None

    if config_path:
        log(f"   ✓ config.json: {config_path.resolve()}")
    else:
        log("   ✓ 未指定配置文件，使用命令行参数与内置默认值")

    if settings.asr_provider != "local":
        log(f"   云端识别: {settings.asr_provider}（自检不上传音频，不测试服务连通性）")
    if settings.asr_provider == "local" or settings.fallback_local:
        try:
            whisper_model_class()
            role = "本地接替" if settings.fallback_local else "本地识别"
            log(f"   ✓ {role}: faster-whisper / {settings.whisper_model}（未加载模型，可用 --prepare-local 试跑并确认设备）")
        except RuntimeError as exc:
            errors.append(str(exc))

    for command in ("ffmpeg", "ffprobe"):
        err = check_command(command)
        if err:
            errors.append(err)
        else:
            log(f"   ✓ {command}: 可用")

    if summary_mode:
        log("   ✓ 摘要: 由本地 Agent 基于全文生成,脚本不自动总结")

    if url:
        try:
            html = fetch_page(url)
            meta = parse_episode(html)
            log(f"   ✓ 小宇宙页面: {meta.title}")
        except Exception as e:
            errors.append(f"小宇宙页面无法访问或解析失败: {e}")

    if errors:
        detail = "\n".join(f"   - {error}" for error in errors)
        raise RuntimeError(f"启动前自检未通过:\n{detail}")

    return meta

# ============================================================
# Step 2: 下载 + 转码 + 按时长切片
# ============================================================

def download(url: str, dst: Path) -> None:
    """下载音频文件"""
    if urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("音频链接必须使用 HTTP 或 HTTPS")
    log("⬇️  下载音频...")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.xiaoyuzhoufm.com/"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp, open(dst, "wb") as f:
        shutil.copyfileobj(resp, f)
    size_mb = dst.stat().st_size / 1024 / 1024
    log(f"   完成 ({size_mb:.1f} MB)")

def probe_duration(path: Path) -> float:
    """用 ffprobe 拿音频时长(秒)"""
    result = run([
        "ffprobe", "-v", "quiet",
        "-show_entries", "format=duration",
        "-of", "csv=p=0",
        str(path),
    ])
    return float(result.stdout.strip())

def transcode_mono(src: Path, dst: Path, audio_bitrate: str) -> None:
    """转单声道 + 64kbps MP3"""
    log("🔄 转码为单声道 MP3...")
    run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(src),
        "-ac", "1",
        "-b:a", audio_bitrate,
        "-vn",
        str(dst),
    ])
    size_mb = dst.stat().st_size / 1024 / 1024
    log(f"   完成 ({size_mb:.1f} MB)")

@dataclass
class Chunk:
    path: Path
    offset: float       # 在原音频中的起始时间(秒)
    duration: float     # 这一片的实际时长(秒)

def slice_by_duration(
    src: Path,
    total_duration: float,
    chunk_seconds: float,
    workdir: Path,
) -> list[Chunk]:
    """用 ffmpeg segment muxer 一次性切片,比循环调用快几十倍"""
    run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(src),
        "-f", "segment",
        "-segment_time", str(chunk_seconds),
        "-c", "copy",
        str(workdir / "chunk_%04d.mp3"),
    ])

    paths = sorted(workdir.glob("chunk_*.mp3"))
    chunks: list[Chunk] = []
    for i, path in enumerate(paths):
        offset = i * chunk_seconds
        duration = probe_duration(path)
        if duration < 0.5:
            continue
        chunks.append(Chunk(path=path, offset=offset, duration=duration))

    log(f"✂️  按 {chunk_seconds:.0f} 秒切分为 {len(chunks)} 段")
    return chunks

# ============================================================
# Step 3: 语音识别
# ============================================================

def whisper_model_class():
    """Keep RSS and cloud-only usage free of any additional Python packages."""
    try:
        from faster_whisper import WhisperModel
    except (ImportError, OSError) as exc:
        raise RuntimeError(
            '本地转录需要 faster-whisper，请在当前环境执行 '
            'python -m pip install "faster-whisper>=1.1,<2" '
            f"（{exc}）"
        ) from None
    return WhisperModel


def resolve_whisper_model(name: str) -> str:
    path = Path(name).expanduser()

    def missing_files(directory: Path) -> list[str]:
        missing = [f for f in ("model.bin", "config.json", "tokenizer.json") if not (directory / f).is_file()]
        if not any((directory / f).is_file() for f in ("vocabulary.txt", "vocabulary.json")):
            missing.append("vocabulary.txt 或 vocabulary.json")
        return missing

    if not path.is_dir():
        if "/" in name or "\\" in name or path.is_absolute():
            raise RuntimeError(f"找不到本地模型目录: {path}")
        try:
            from faster_whisper.utils import download_model
            try:
                cached = Path(download_model(name, local_files_only=True))
            except FileNotFoundError:
                cached = None
            # An interrupted download may leave a snapshot with only some files.
            if cached is None or missing_files(cached):
                log("模型尚未完整缓存，将从 Hugging Face 下载。")
                cached = Path(download_model(name))
            path = cached
        except Exception as exc:
            raise RuntimeError(
                f"无法获取 Whisper 模型 {name}（{type(exc).__name__}）。请核对模型名和网络，"
                "或用 --whisper-model 指定已下载的模型目录。"
            ) from exc
    # Even local_files_only can trigger a tokenizer fetch if tokenizer.json is absent.
    missing = missing_files(path)
    if missing:
        raise RuntimeError(f"本地模型目录不完整: {path}，缺少 {', '.join(missing)}")
    return str(path.resolve())


def cuda_compute_type() -> str | None:
    """Ask the same runtime that faster-whisper uses, without requiring PyTorch."""
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            types = ctranslate2.get_supported_compute_types("cuda")
            return "float16" if "float16" in types else "auto"
    except (AttributeError, ImportError, OSError, RuntimeError, ValueError, MemoryError) as exc:
        log(f"CUDA 检测失败（{type(exc).__name__}），改用 CPU。")
    return None


def whisper_segments(model, audio: str | None, language: str | None) -> list[tuple[float, float, str]]:
    if audio is None:
        # --prepare-local must exercise native libraries loaded only at first inference.
        import numpy as np
        silence = np.zeros(16000, dtype=np.float32)
        segments, _ = model.transcribe(silence, language="en", beam_size=1, vad_filter=False)
    else:
        segments, _ = model.transcribe(audio, language=language, vad_filter=True)
    # Inference is lazy. Publish a chunk only after the whole iterator succeeds.
    return [(s.start, s.end, s.text.strip()) for s in segments if s.text.strip()]


@lru_cache(maxsize=1)
def _cuda_model(path: str, compute_type: str):
    try:
        return whisper_model_class()(path, device="cuda", compute_type=compute_type, local_files_only=True)
    except ValueError as exc:
        # Unsupported computation types can fail here. Invalid transcription options should propagate.
        raise RuntimeError("CUDA 模型初始化失败") from exc


def _cuda_segments(path: str, compute_type: str, audio: str | None, language: str | None):
    return whisper_segments(_cuda_model(path, compute_type), audio, language)


class LocalWhisper:
    """One local model per episode. A native CUDA crash must not take down the CLI."""

    def __init__(self, name: str):
        self.model_cls = whisper_model_class()
        self.path = resolve_whisper_model(name)
        self.cuda_precision = cuda_compute_type()
        self.worker = None
        self.cpu = None
        log(f"加载本地 Whisper 模型: {name}")
        if not self.cuda_precision:
            self._load_cpu()

    @property
    def device_label(self) -> str:
        return "CPU / int8" if self.cpu is not None else f"CUDA / {self.cuda_precision}"

    def _load_cpu(self) -> None:
        try:
            self.cpu = self.model_cls(self.path, device="cpu", compute_type="int8", local_files_only=True)
        except Exception as exc:
            raise RuntimeError(
                f"无法加载本地 Whisper 模型（{type(exc).__name__}）。请核对已下载的模型目录，"
                "使用 --prepare-local --whisper-model <模型名或路径> 检查。"
            ) from exc
        log(f"本地识别设备: {self.device_label}")

    def close(self) -> None:
        if self.worker is not None:
            self.worker.shutdown()
            self.worker = None

    def transcribe(self, audio: str | None, language: str | None = None) -> list[tuple[float, float, str]]:
        if self.cpu is None:
            try:
                if self.worker is None:
                    import multiprocessing
                    log(f"本地识别设备: {self.device_label}")
                    # CUDA cannot safely reuse a forked context. Keep one spawned worker across chunks.
                    self.worker = concurrent.futures.ProcessPoolExecutor(
                        max_workers=1, mp_context=multiprocessing.get_context("spawn")
                    )
                return self.worker.submit(_cuda_segments, self.path, self.cuda_precision, audio, language).result()
            except (ImportError, RuntimeError, OSError, MemoryError) as exc:
                self.close()
                log(f"⚠️ 在 CUDA 上处理失败（{type(exc).__name__}），本次改用 CPU 重试。")
            self._load_cpu()
        return whisper_segments(self.cpu, audio, language)


class AsrRequestError(RuntimeError):
    """A cloud request failed. Exclude signed URLs and response payloads from logs."""


def http_request(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    params: dict[str, str | int] | None = None,
    timeout: int = 60,
) -> tuple[bytes, object]:
    if params:
        query = urllib.parse.urlencode(params)
        separator = "&" if "?" in url else "?"
        url = f"{url}{separator}{query}"
    try:
        req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        e.close()
        raise AsrRequestError(f"HTTP {e.code} 请求失败") from None
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise AsrRequestError(f"网络请求失败（{type(e).__name__}）") from None

def http_json_request(
    url: str,
    *,
    method: str = "GET",
    json_body: dict | None = None,
    raw_body: bytes | str | None = None,
    headers: dict[str, str] | None = None,
    params: dict[str, str | int] | None = None,
    timeout: int = 60,
) -> tuple[dict, object]:
    request_headers = dict(headers or {})
    data: bytes | None = None
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    elif raw_body is not None:
        data = raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body
    body, response_headers = http_request(
        url,
        method=method,
        data=data,
        headers=request_headers,
        params=params,
        timeout=timeout,
    )
    text = body.decode("utf-8", errors="ignore")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        raise AsrRequestError("接口未返回有效 JSON") from None
    if not isinstance(parsed, dict):
        raise AsrRequestError("接口返回 JSON 顶层不是 object")
    return parsed, response_headers

def crc32_hex(data: bytes) -> str:
    return format(zlib.crc32(data) & 0xFFFFFFFF, "08x")

def slice_with_overlap(
    src: Path,
    total_duration: float,
    chunk_seconds: int,
    overlap_seconds: int,
    workdir: Path,
    audio_bitrate: str,
) -> list[Chunk]:
    """为必剪或本地识别切长音频。短音频不切,长音频按重叠窗口切。"""
    if total_duration <= chunk_seconds:
        return [Chunk(path=src, offset=0.0, duration=total_duration)]

    step_seconds = chunk_seconds - overlap_seconds
    chunks: list[Chunk] = []
    start = 0.0
    idx = 0
    while start < total_duration:
        end = min(start + chunk_seconds, total_duration)
        duration = end - start
        if duration < 1.0:
            break
        path = workdir / f"free_asr_chunk_{idx:04d}.mp3"
        run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", f"{start:.3f}",
            "-t", f"{duration:.3f}",
            "-i", str(src),
            "-ac", "1",
            "-b:a", audio_bitrate,
            "-vn",
            str(path),
        ])
        actual_duration = probe_duration(path)
        chunks.append(Chunk(path=path, offset=start, duration=actual_duration))
        idx += 1
        if end >= total_duration:
            break
        start += step_seconds

    log(
        f"✂️  音频切分: {len(chunks)} 片, "
        f"每片 {chunk_seconds // 60} 分钟,重叠 {overlap_seconds} 秒"
    )
    return chunks

def offset_segments(
    segments: list[tuple[float, float, str]],
    offset: float,
) -> list[tuple[float, float, str]]:
    return [(start + offset, end + offset, text) for start, end, text in segments]

def slice_long_audio_parts(
    src: Path,
    total_duration: float,
    part_seconds: int,
    overlap_seconds: int,
    workdir: Path,
    audio_bitrate: str,
) -> list[Chunk]:
    """Split very long audio into larger resumable ASR parts before small chunking."""
    if part_seconds <= 0 or total_duration <= part_seconds:
        return [Chunk(path=src, offset=0.0, duration=total_duration)]

    step_seconds = part_seconds - overlap_seconds
    parts_dir = workdir / "long_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    parts: list[Chunk] = []
    start = 0.0
    idx = 0
    while start < total_duration:
        end = min(start + part_seconds, total_duration)
        duration = end - start
        if duration < 1.0:
            break
        path = parts_dir / f"long_part_{idx:04d}.mp3"
        run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", f"{start:.3f}",
            "-t", f"{duration:.3f}",
            "-i", str(src),
            "-ac", "1",
            "-b:a", audio_bitrate,
            "-vn",
            str(path),
        ])
        actual_duration = probe_duration(path)
        parts.append(Chunk(path=path, offset=start, duration=actual_duration))
        idx += 1
        if end >= total_duration:
            break
        start += step_seconds

    log(
        f"Long audio pre-split: {len(parts)} parts, "
        f"{part_seconds // 60} min each, {overlap_seconds}s overlap"
    )
    return parts

def slice_long_audio_parts_by_count(
    src: Path,
    total_duration: float,
    part_count: int,
    overlap_seconds: int,
    workdir: Path,
    audio_bitrate: str,
) -> list[Chunk]:
    """Split very long audio into an exact number of large FFmpeg parts."""
    if part_count <= 1:
        return [Chunk(path=src, offset=0.0, duration=total_duration)]

    part_seconds = total_duration / part_count
    parts_dir = workdir / "long_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    parts: list[Chunk] = []
    for idx in range(part_count):
        base_start = idx * part_seconds
        base_end = total_duration if idx == part_count - 1 else (idx + 1) * part_seconds
        start = max(0.0, base_start - (overlap_seconds if idx > 0 else 0))
        end = min(total_duration, base_end + (overlap_seconds if idx < part_count - 1 else 0))
        duration = end - start
        if duration < 1.0:
            continue
        path = parts_dir / f"long_part_{idx:04d}.mp3"
        run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", f"{start:.3f}",
            "-t", f"{duration:.3f}",
            "-i", str(src),
            "-ac", "1",
            "-b:a", audio_bitrate,
            "-vn",
            str(path),
        ])
        actual_duration = probe_duration(path)
        parts.append(Chunk(path=path, offset=start, duration=actual_duration))

    log(
        f"Long audio pre-split: {len(parts)} parts by count, "
        f"{overlap_seconds}s overlap"
    )
    return parts

def normalize_for_overlap(text: str) -> str:
    return re.sub(r"\W+", "", text.lower())

def segment_text_similarity(a: str, b: str) -> float:
    left = normalize_for_overlap(a)
    right = normalize_for_overlap(b)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return difflib.SequenceMatcher(None, left, right).ratio()

def is_probable_overlap_duplicate(
    candidate: tuple[float, float, str],
    existing: tuple[float, float, str],
    overlap_seconds: int,
) -> bool:
    start, end, text = candidate
    prev_start, prev_end, prev_text = existing
    time_overlap = min(end, prev_end) - max(start, prev_start)
    near_overlap_window = abs(start - prev_start) <= max(2, overlap_seconds)
    if time_overlap <= 0 and not near_overlap_window:
        return False
    return segment_text_similarity(text, prev_text) >= 0.82

def merge_overlapped_segments(
    segments: list[tuple[float, float, str]],
    overlap_seconds: int,
) -> list[tuple[float, float, str]]:
    """合并重叠切片结果。时间重叠且文本相似时保留较早片段。"""
    merged: list[tuple[float, float, str]] = []
    for segment in sorted(segments, key=lambda item: (item[0], item[1])):
        if not segment[2].strip():
            continue
        if any(is_probable_overlap_duplicate(segment, prev, overlap_seconds) for prev in merged[-12:]):
            continue
        merged.append(segment)
    return merged

def append_transcript_text(left: str, right: str) -> str:
    left = left.strip()
    right = right.strip()
    if not left:
        return right
    if not right:
        return left
    if re.search(r"[，。！？!?；;：:、,.]$", left) or re.search(r"^[，。！？!?；;：:、,.]", right):
        return left + right
    return f"{left} {right}"

def coalesce_segments(
    segments: list[tuple[float, float, str]],
    *,
    max_seconds: int,
    max_gap_seconds: float = 3.0,
) -> list[tuple[float, float, str]]:
    """把字幕级短句合并成更适合播客全文稿的段落。"""
    if not segments:
        return []
    merged: list[tuple[float, float, str]] = []
    cur_start: float | None = None
    cur_end: float | None = None
    cur_text = ""

    for start, end, text in sorted(segments, key=lambda item: (item[0], item[1])):
        text = text.strip()
        if not text:
            continue
        if cur_start is None or cur_end is None:
            cur_start, cur_end, cur_text = start, end, text
            continue

        would_duration = end - cur_start
        gap = start - cur_end
        if would_duration <= max_seconds and gap <= max_gap_seconds:
            cur_end = max(cur_end, end)
            cur_text = append_transcript_text(cur_text, text)
        else:
            merged.append((cur_start, cur_end, cur_text))
            cur_start, cur_end, cur_text = start, end, text

    if cur_start is not None and cur_end is not None and cur_text:
        merged.append((cur_start, cur_end, cur_text))
    return merged

def parse_bcut_segments(resp_data: dict) -> list[tuple[float, float, str]]:
    segments: list[tuple[float, float, str]] = []
    for utterance in resp_data.get("utterances") or []:
        text = (utterance.get("transcript") or "").strip()
        if not text:
            continue
        start = float(utterance.get("start_time") or 0) / 1000.0
        end = float(utterance.get("end_time") or 0) / 1000.0
        segments.append((start, end, text))
    return segments

class BcutStopped(Exception):
    """Another chunk has already reported the root cause."""


def checked_bcut_url(value: object) -> str:
    """Reject missing or malformed API responses without logging signed addresses."""
    if isinstance(value, str):
        try:
            parsed = urllib.parse.urlsplit(value)
            if parsed.scheme in ("https", "http") and parsed.hostname:
                return value.strip()
        except ValueError:
            pass
    raise AsrRequestError("必剪返回的音频传输地址无效")


def transcribe_with_bcut(
    audio_path: Path, label: str | None = None, *, stop: threading.Event | None = None,
) -> list[tuple[float, float, str]]:
    """调用 B 站「必剪」云端 ASR。免 key,非官方接口。"""
    stop = stop or threading.Event()

    def check_stop() -> None:
        if stop.is_set():
            raise BcutStopped()

    def request_json(url, **kwargs):
        check_stop()
        response, _ = http_json_request(url, **kwargs)
        code = response.get("code", 0)
        if code not in (0, "0"):
            safe_code = str(code) if re.fullmatch(r"-?\d{1,10}", str(code)) else "未知"
            raise AsrRequestError(f"必剪接口拒绝请求（code={safe_code}）")
        data = response.get("data")
        if not isinstance(data, dict):
            raise AsrRequestError("必剪响应缺少 data")
        return data

    check_stop()
    file_binary = audio_path.read_bytes()
    headers = {
        "User-Agent": "Bilibili/1.0.0 (https://www.bilibili.com)",
        "Content-Type": "application/json",
    }

    suffix = f" ({label})" if label else ""
    log(f"🎙️  调用必剪 BcutASR,免费免配置{suffix}...")
    upload_info = request_json(
        BCUT_API_REQ_UPLOAD,
        method="POST",
        json_body={
            "type": 2,
            "name": "audio.mp3",
            "size": len(file_binary),
            "ResourceFileType": "mp3",
            "model_id": BCUT_MODEL_ID,
        },
        headers=headers,
        timeout=60,
    )
    upload_urls = upload_info.get("upload_urls") or []
    if not isinstance(upload_urls, list) or not upload_urls:
        raise AsrRequestError("必剪未返回上传地址")
    upload_urls = [checked_bcut_url(url) for url in upload_urls]
    try:
        per_size = int(upload_info.get("per_size") or len(file_binary))
    except (TypeError, ValueError, OverflowError):
        raise AsrRequestError("必剪返回的分片大小无效") from None
    if per_size <= 0:
        raise AsrRequestError("必剪返回的分片大小无效")

    etags: list[str] = []
    for idx, upload_url in enumerate(upload_urls):
        check_stop()
        start = idx * per_size
        end = min((idx + 1) * per_size, len(file_binary))
        log(f"   上传分片 {idx + 1}/{len(upload_urls)}... ", end="")
        _, upload_headers = http_request(
            upload_url,
            method="PUT",
            data=file_binary[start:end],
            headers=headers,
            timeout=180,
        )
        etag = upload_headers.get("Etag") or upload_headers.get("ETag")
        if etag:
            etags.append(etag)
        log("✓")

    commit_data = request_json(
        BCUT_API_COMMIT_UPLOAD,
        method="POST",
        json_body={
            "InBossKey": upload_info.get("in_boss_key"),
            "ResourceId": upload_info.get("resource_id"),
            "Etags": ",".join(etags) if etags else "",
            "UploadId": upload_info.get("upload_id"),
            "model_id": BCUT_MODEL_ID,
        },
        headers=headers,
        timeout=60,
    )
    download_url = checked_bcut_url(commit_data.get("download_url"))

    task_data = request_json(
        BCUT_API_CREATE_TASK,
        method="POST",
        json_body={"resource": download_url, "model_id": BCUT_MODEL_ID},
        headers=headers,
        timeout=60,
    )
    task_id = task_data.get("task_id")
    if not isinstance(task_id, (str, int)) or not str(task_id).strip():
        raise AsrRequestError("必剪创建任务失败")

    started = time.monotonic()
    interval = 2
    while time.monotonic() - started < 900:
        result_data = request_json(
            BCUT_API_QUERY_RESULT,
            params={"model_id": BCUT_MODEL_ID, "task_id": task_id},
            headers=headers,
            timeout=60,
        )
        state = result_data.get("state")
        if state in (4, "4"):
            result_text = result_data.get("result") or "{}"
            try:
                result = json.loads(result_text) if isinstance(result_text, str) else result_text
                return parse_bcut_segments(result)
            except (ValueError, TypeError, AttributeError):
                raise AsrRequestError("必剪识别结果无法解析") from None
        if state not in (0, 1, 2, 3, "0", "1", "2", "3"):
            raise AsrRequestError("必剪识别任务失败或返回了未知状态")
        if stop.wait(interval):
            raise BcutStopped()
        interval = min(5, interval + 1)

    raise AsrRequestError("必剪识别等待超时")

class RecognitionSession:
    """One episode, including all of its long-audio parts. Never resume a rejected cloud request."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.local_only = settings.asr_provider == "local"
        self.used_bcut = False
        self.model = None

    def local_segments(self, chunk: Chunk) -> list[tuple[float, float, str]]:
        if self.model is None:
            self.model = LocalWhisper(self.settings.whisper_model)
        return self.model.transcribe(str(chunk.path), language=self.settings.whisper_language)

    def close(self) -> None:
        if self.model is not None:
            self.model.close()

    def cloud_chunks(
        self, chunks: list[Chunk], results: dict[int, list[tuple[float, float, str]]],
    ) -> None:
        stop = threading.Event()
        queue = iter(enumerate(chunks))
        lock = threading.Lock()

        def worker() -> None:
            while not stop.is_set():
                with lock:
                    item = next(queue, None)
                if item is None:
                    return
                index, chunk = item
                label = f"{index + 1}/{len(chunks)}"
                try:
                    segments = transcribe_with_bcut(chunk.path, label=label, stop=stop)
                    if not segments and self.settings.fallback_local:
                        raise AsrRequestError("必剪分片未返回文字")
                except BcutStopped:
                    return
                except Exception:
                    stop.set()
                    raise
                with lock:
                    results[index] = segments
                log(f"   必剪分片 {label} 完成: {len(segments)} 段")

        # At most one job per worker. Queued audio is never handed to the executor.
        workers = min(self.settings.free_asr_workers, len(chunks))
        if workers <= 1:
            worker()
            return
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(worker) for _ in range(workers)]
            for future in concurrent.futures.as_completed(futures):
                future.result()

    def transcribe(self, path: Path, duration: float, workdir: Path) -> list[tuple[float, float, str]]:
        settings = self.settings
        chunks = slice_with_overlap(
            path, duration, settings.free_asr_chunk_minutes * 60,
            settings.free_asr_overlap_seconds, workdir, settings.audio_bitrate,
        )
        results: dict[int, list[tuple[float, float, str]]] = {}
        if not self.local_only:
            try:
                self.cloud_chunks(chunks, results)
            except AsrRequestError as exc:
                if not settings.fallback_local:
                    raise AsrRequestError(
                        f"必剪请求已停止（{exc}）。请稍后再试，或安装 faster-whisper 后使用 "
                        "--asr-provider local 本地转录。"
                    ) from exc
                self.local_only = True
                log(f"⚠️ 必剪请求已停止（{exc}），保留本组已完成的 {len(results)} 片，后续使用本机识别。")
            if results:
                self.used_bcut = True

        all_segments = []
        for index, chunk in enumerate(chunks):
            if index not in results:
                log(f"本地转录分片 {index + 1}/{len(chunks)}，起点 {format_timestamp(chunk.offset)}")
                results[index] = self.local_segments(chunk)
            all_segments.extend(offset_segments(results[index], chunk.offset))
        if len(chunks) < 2:
            return all_segments
        return merge_overlapped_segments(all_segments, settings.free_asr_overlap_seconds)

    def provider(self) -> str:
        if not self.local_only:
            return "bcut"
        return "bcut+local" if self.used_bcut else "local"


def transcribe_with_bcut_long_parts(
    session: RecognitionSession,
    audio_path: Path,
    duration: float,
    workdir: Path,
) -> list[tuple[float, float, str]]:
    settings = session.settings
    threshold_seconds = settings.long_audio_threshold_minutes * 60
    part_seconds = settings.long_audio_part_minutes * 60
    if (
        settings.long_audio_threshold_minutes <= 0
        or duration <= threshold_seconds
    ):
        return session.transcribe(audio_path, duration, workdir)

    if settings.long_audio_parts > 1:
        parts = slice_long_audio_parts_by_count(
            audio_path,
            duration,
            settings.long_audio_parts,
            settings.long_audio_overlap_seconds,
            workdir,
            settings.audio_bitrate,
        )
    else:
        parts = slice_long_audio_parts(
            audio_path,
            duration,
            part_seconds,
            settings.long_audio_overlap_seconds,
            workdir,
            settings.audio_bitrate,
        )
    all_segments: list[tuple[float, float, str]] = []
    for idx, part in enumerate(parts):
        part_workdir = workdir / f"long_part_work_{idx:04d}"
        part_workdir.mkdir(parents=True, exist_ok=True)
        label = f"part {idx + 1}/{len(parts)} {format_timestamp(part.offset)}-{format_timestamp(part.offset + part.duration)}"
        log(f"Transcribing long-audio {label}")
        part_segments = session.transcribe(part.path, part.duration, part_workdir)
        all_segments.extend(offset_segments(part_segments, part.offset))
        log(f"   Long-audio part {idx + 1}/{len(parts)} done: {len(part_segments)} segments")

    merged = merge_overlapped_segments(
        all_segments,
        max(settings.long_audio_overlap_seconds, settings.free_asr_overlap_seconds),
    )
    log(f"Long-audio merge complete: {len(all_segments)} segments -> {len(merged)} segments")
    return merged

def jianying_tdid() -> str:
    year_digit = str(datetime.now().year)[3]
    prefix = 390 + int(year_digit)
    suffix = "3278516897751" if int(year_digit) % 2 != 0 else f"{uuid.getnode():013d}"
    return f"{prefix}{suffix}"

def jianying_sign(path: str, tdid: str) -> tuple[str, str]:
    current_time = str(int(time.time()))
    resp, _ = http_json_request(
        JIANYING_SIGN_URL,
        method="POST",
        json_body={
            "url": path,
            "current_time": current_time,
            "pf": "4",
            "appvr": "6.6.0",
            "tdid": tdid,
        },
        headers={
            "User-Agent": "podcast-bridge/1.0",
            "tdid": tdid,
            "t": current_time,
        },
        timeout=30,
    )
    sign_value = (resp.get("sign") or "").strip()
    if not sign_value:
        raise RuntimeError(f"剪映签名服务未返回 sign: {resp}")
    return sign_value.lower(), current_time

def jianying_headers(path: str, tdid: str) -> dict[str, str]:
    sign_value, device_time = jianying_sign(path, tdid)
    return {
        "User-Agent": "Cronet/TTNetVersion:d4572e53 2024-06-12 QuicVersion:4bf243e0 2023-04-17",
        "appvr": "6.6.0",
        "device-time": device_time,
        "pf": "4",
        "sign": sign_value,
        "sign-ver": "1",
        "tdid": tdid,
    }

def hmac_sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

def aws_signature_key(secret_key: str, date_stamp: str, region_name: str, service_name: str) -> bytes:
    k_date = hmac_sign(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = hmac_sign(k_date, region_name)
    k_service = hmac_sign(k_region, service_name)
    return hmac_sign(k_service, "aws4_request")

def aws_signature(
    secret_key: str,
    request_parameters: str,
    headers: dict[str, str],
    method: str = "GET",
    payload: str = "",
    region: str = "cn",
    service: str = "vod",
) -> str:
    canonical_headers = "\n".join([f"{key}:{value}" for key, value in headers.items()]) + "\n"
    signed_headers = ";".join(headers.keys())
    payload_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    canonical_request = (
        f"{method}\n/\n{request_parameters}\n"
        f"{canonical_headers}\n{signed_headers}\n{payload_hash}"
    )
    amz_date = headers["x-amz-date"]
    date_stamp = amz_date.split("T")[0]
    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = (
        "AWS4-HMAC-SHA256\n"
        f"{amz_date}\n{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )
    signing_key = aws_signature_key(secret_key, date_stamp, region, service)
    return hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

def parse_jianying_segments(resp_data: dict) -> list[tuple[float, float, str]]:
    segments: list[tuple[float, float, str]] = []
    for utterance in ((resp_data.get("data") or {}).get("utterances") or []):
        text = (utterance.get("text") or "").strip()
        if not text:
            continue
        start = float(utterance.get("start_time") or 0) / 1000.0
        end = float(utterance.get("end_time") or 0) / 1000.0
        segments.append((start, end, text))
    return segments

def transcribe_with_jianying(audio_path: Path, duration: float) -> list[tuple[float, float, str]]:
    """调用字节「剪映」云端 ASR。依赖 VideoCaptioner 公共签名服务。"""
    file_binary = audio_path.read_bytes()
    crc = crc32_hex(file_binary)
    tdid = jianying_tdid()

    log("🎙️  调用剪映 JianYingASR,免费免配置(依赖公共签名服务)...")
    upload_sign, _ = http_json_request(
        JIANYING_API_BASE_URL + "/lv/v1/upload_sign",
        method="POST",
        json_body={"biz": "pc-recognition"},
        headers=jianying_headers("/lv/v1/upload_sign", tdid),
        timeout=60,
    )
    upload_data = upload_sign.get("data") or {}
    access_key = upload_data.get("access_key_id")
    secret_key = upload_data.get("secret_access_key")
    session_token = upload_data.get("session_token")
    if not (access_key and secret_key and session_token):
        raise RuntimeError(f"剪映 upload_sign 返回异常: {upload_sign}")

    request_parameters = (
        f"Action=ApplyUploadInner&FileSize={len(file_binary)}&FileType=object&IsInner=1"
        "&SpaceName=lv-mac-recognition&Version=2020-11-19&s=5y0udbjapi"
    )
    now_utc = datetime.now(timezone.utc)
    amz_date = now_utc.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now_utc.strftime("%Y%m%d")
    auth_headers = {"x-amz-date": amz_date, "x-amz-security-token": session_token}
    signature = aws_signature(secret_key, request_parameters, auth_headers)
    auth_headers["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{date_stamp}/cn/vod/aws4_request, "
        f"SignedHeaders=x-amz-date;x-amz-security-token, Signature={signature}"
    )
    store_infos, _ = http_json_request(
        f"https://vod.bytedanceapi.com/?{request_parameters}",
        headers=auth_headers,
        timeout=60,
    )
    upload_address = ((store_infos.get("Result") or {}).get("UploadAddress") or {})
    store_info = (upload_address.get("StoreInfos") or [{}])[0]
    store_uri = store_info.get("StoreUri")
    auth = store_info.get("Auth")
    upload_id = store_info.get("UploadID")
    session_key = upload_address.get("SessionKey")
    upload_host = (upload_address.get("UploadHosts") or [""])[0]
    if not (store_uri and auth and upload_id and session_key and upload_host):
        raise RuntimeError(f"剪映上传授权返回异常: {store_infos}")

    upload_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Authorization": auth,
        "Content-CRC32": crc,
    }
    upload_url = f"https://{upload_host}/{store_uri}?partNumber=1&uploadID={upload_id}"
    upload_resp, _ = http_json_request(
        upload_url,
        method="PUT",
        raw_body=file_binary,
        headers=upload_headers,
        timeout=300,
    )
    if upload_resp.get("success") != 0:
        raise RuntimeError(f"剪映上传文件失败: {upload_resp}")

    check_url = f"https://{upload_host}/{store_uri}?uploadID={upload_id}"
    http_json_request(
        check_url,
        method="POST",
        raw_body=f"1:{crc}",
        headers=upload_headers,
        timeout=60,
    )
    commit_url = (
        f"https://{upload_host}/{store_uri}?uploadID={upload_id}"
        f"&partNumber=1&x-amz-security-token={urllib.parse.quote(str(session_token))}"
    )
    http_request(commit_url, method="PUT", data=file_binary, headers=upload_headers, timeout=300)

    submit_payload = {
        "adjust_endtime": 200,
        "audio": store_uri,
        "caption_type": 2,
        "client_request_id": str(uuid.uuid4()),
        "max_lines": 1,
        "songs_info": [{"end_time": int(duration * 1000), "id": "", "start_time": 0}],
        "words_per_line": 16,
    }
    submit_resp, _ = http_json_request(
        JIANYING_API_BASE_URL + "/lv/v1/audio_subtitle/submit",
        method="POST",
        json_body=submit_payload,
        headers=jianying_headers("/lv/v1/audio_subtitle/submit", tdid),
        timeout=60,
    )
    if submit_resp.get("ret") != "0":
        raise RuntimeError(f"剪映 ASR 提交失败: {submit_resp}")
    query_id = ((submit_resp.get("data") or {}).get("id") or "").strip()
    if not query_id:
        raise RuntimeError(f"剪映 ASR 未返回任务 id: {submit_resp}")

    for poll in range(1, 181):
        query_resp, _ = http_json_request(
            JIANYING_API_BASE_URL + "/lv/v1/audio_subtitle/query",
            method="POST",
            json_body={"id": query_id, "pack_options": {"need_attribute": True}},
            headers=jianying_headers("/lv/v1/audio_subtitle/query", tdid),
            timeout=60,
        )
        if query_resp.get("ret") != "0":
            raise RuntimeError(f"剪映 ASR 查询失败: {query_resp}")
        if "utterances" in (query_resp.get("data") or {}):
            return parse_jianying_segments(query_resp)
        if poll % 10 == 0:
            log(f"   等待剪映识别结果... {poll * 2}s")
        time.sleep(2)

    raise RuntimeError("剪映 ASR 等待超时。可稍后重试,或改用 --asr-provider bcut。")

def transcribe_with_provider(
    settings: Settings,
    mono_path: Path,
    duration: float,
    workdir: Path,
) -> tuple[list[tuple[float, float, str]], str]:
    if settings.asr_provider in ("bcut", "local"):
        with closing(RecognitionSession(settings)) as session:
            if settings.asr_provider == "local":
                segments = session.transcribe(mono_path, duration, workdir)
            else:
                segments = transcribe_with_bcut_long_parts(session, mono_path, duration, workdir)
            return segments, session.provider()
    if settings.asr_provider == "jianying":
        return transcribe_with_jianying(mono_path, duration), "jianying"
    raise RuntimeError(f"未知 ASR provider: {settings.asr_provider}")

def provider_display_name(provider: str | Settings) -> str:
    if isinstance(provider, Settings):
        provider = provider.asr_provider
    if provider == "local":
        return "faster-whisper (本地)"
    if provider == "bcut+local":
        return "BcutASR (必剪) + faster-whisper (本地)"
    if provider == "bcut":
        return "BcutASR (必剪)"
    if provider == "jianying":
        return "JianYingASR (剪映)"
    return provider

# ============================================================
# Step 4: 清洗和章节
# ============================================================

def clean_transcript_text(text: str) -> str:
    cleaned = text.strip()
    for old, new in TERM_REPLACEMENTS:
        cleaned = cleaned.replace(old, new)
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"([。！？!?])\1+", r"\1", cleaned)
    return cleaned.strip()

def infer_chapter_title(text: str) -> str:
    """摘录当前时间窗口中的原话，避免用预设主题替代节目内容。"""
    sentences = [s.strip() for s in re.split(r"[。！？!?]", text) if len(s.strip()) >= 8]
    if sentences:
        candidate = sentences[0]
        return candidate[:28] + ("..." if len(candidate) > 28 else "")
    return text.strip()[:28] or "本段讨论"

def build_chapters(
    segments: list[tuple[float, float, str]],
    *,
    window_seconds: int = 300,
) -> list[Chapter]:
    if not segments:
        return []

    chapters: list[Chapter] = []
    bucket_start = segments[0][0]
    bucket_end = bucket_start
    bucket_texts: list[str] = []

    for start, end, text in segments:
        if bucket_texts and start - bucket_start >= window_seconds:
            joined = " ".join(bucket_texts)
            chapters.append(Chapter(bucket_start, bucket_end, infer_chapter_title(joined)))
            bucket_start = start
            bucket_texts = []
        bucket_end = end
        if text:
            bucket_texts.append(text)

    if bucket_texts:
        joined = " ".join(bucket_texts)
        chapters.append(Chapter(bucket_start, bucket_end, infer_chapter_title(joined)))

    return chapters

# ============================================================
# Step 5: 输出 Markdown
# ============================================================

def write_markdown(
    output: Path,
    meta: EpisodeMeta,
    source_url: str,
    duration: float,
    segments: list[tuple[float, float, str]],
    model: str,
    chapters: list[Chapter] | None = None,
    title_suffix: str | None = None,
    part_range: tuple[float, float] | None = None,
) -> None:
    """生成最终的 Markdown 文件"""
    from datetime import datetime

    display_title = f"{meta.title}{title_suffix or ''}"
    lines: list[str] = [
        f"# {display_title}",
        "",
        f"- **来源**: {source_url}",
    ]
    if meta.podcast:
        lines.append(f"- **节目**: {meta.podcast}")
    lines.extend([
        f"- **时长**: {format_timestamp(duration)}",
        f"- **转录时间**: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"- **模型**: {model}",
        "",
        "---",
        "",
    ])

    if part_range:
        insert_at = max(0, len(lines) - 3)
        lines.insert(insert_at, f"- **片段**: {format_timestamp(part_range[0])} - {format_timestamp(part_range[1])}")

    if chapters:
        lines.extend(["## 章节", ""])
        for chapter in chapters:
            lines.append(f"- **{format_timestamp(chapter.start)}** {chapter.title}")
        lines.extend(["", "---", ""])

    for start, end, text in segments:
        if not text:  # 跳过空段
            continue
        lines.append(f"**[{format_timestamp(start)} - {format_timestamp(end)}]** {text}")
        lines.append("")

    output.write_text("\n".join(lines), encoding="utf-8")

def segments_to_index_text(segments: list[tuple[float, float, str]]) -> str:
    return "\n".join(
        f"[{format_timestamp(start)} - {format_timestamp(end)}] {text}"
        for start, end, text in segments
        if text
    )

def should_split_long_audio_output(settings: Settings, duration: float) -> bool:
    if settings.long_audio_threshold_minutes <= 0:
        return False
    return duration > settings.long_audio_threshold_minutes * 60

def split_segments_in_halves(
    segments: list[tuple[float, float, str]],
    duration: float,
) -> tuple[list[tuple[float, float, str]], list[tuple[float, float, str]], float]:
    midpoint = duration / 2
    first = [segment for segment in segments if segment[0] < midpoint]
    second = [segment for segment in segments if segment[0] >= midpoint]
    if not first or not second:
        half = max(1, len(segments) // 2)
        first = segments[:half]
        second = segments[half:]
    return first, second, midpoint

def part_output_path(output_path: Path, suffix: str) -> Path:
    return output_path.with_name(f"{output_path.stem}_{suffix}{output_path.suffix}")

def transcribe_episode(
    settings: Settings,
    source_url: str,
    *,
    preflight_meta: EpisodeMeta | None = None,
    output_path: Path | None = None,
    summary_mode: str | None = None,
    chapters_enabled: bool = False,
    chapter_window: int = 300,
    clean: bool = True,
) -> TranscribeResult:
    """转录单集播客。source_url 可以是小宇宙页面,也可以配合 preflight_meta 传入 RSS 音频。"""
    workdir = Path(tempfile.mkdtemp(prefix=f"xyz_{os.getpid()}_"))
    log(f"📁 工作目录: {workdir}")

    try:
        t0 = time.time()

        log("🔍 解析单集信息...")
        if preflight_meta:
            meta = preflight_meta
        else:
            html = fetch_page(source_url)
            meta = parse_episode(html)
        log(f"   标题: {meta.title}")

        raw_suffix = Path(meta.audio_url.split("?")[0]).suffix or ".mp3"
        raw_path = workdir / f"original{raw_suffix}"
        t1 = time.time()
        download(meta.audio_url, raw_path)
        log(f"   ⏱ 下载耗时: {time.time() - t1:.1f}s")

        duration = probe_duration(raw_path)
        log(f"⏱️  时长: {format_timestamp(duration)}")

        mono_path = workdir / "mono.mp3"
        t2 = time.time()
        transcode_mono(raw_path, mono_path, settings.audio_bitrate)
        log(f"   ⏱ 转码耗时: {time.time() - t2:.1f}s")

        t4 = time.time()
        segments, actual_provider = transcribe_with_provider(settings, mono_path, duration, workdir)
        log(f"   ⏱ 转录耗时: {time.time() - t4:.1f}s")

        if clean:
            segments = [
                (start, end, clean_transcript_text(text))
                for start, end, text in segments
            ]

        before_coalesce = len(segments)
        segments = coalesce_segments(segments, max_seconds=settings.segment_seconds)
        if not segments:
            raise RuntimeError("语音识别没有返回有效文字，未生成或覆盖转录稿。")
        if len(segments) != before_coalesce:
            log(f"🧩 合并短句: {before_coalesce} 段 -> {len(segments)} 段")

        if output_path is None:
            output_path = Path.cwd() / f"{sanitize_filename(meta.title)}.md"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        model_name = provider_display_name(actual_provider)
        if actual_provider in ("local", "bcut+local"):
            model_name += f" / {Path(settings.whisper_model).name}"
        output_paths: tuple[Path, ...]
        if should_split_long_audio_output(settings, duration) and len(segments) > 1:
            first_segments, second_segments, midpoint = split_segments_in_halves(segments, duration)
            first_path = part_output_path(output_path, "上集")
            second_path = part_output_path(output_path, "下集")
            write_markdown(
                first_path,
                meta,
                source_url,
                duration,
                first_segments,
                model_name,
                chapters=build_chapters(first_segments, window_seconds=chapter_window) if chapters_enabled else None,
                title_suffix="（上集）",
                part_range=(0.0, midpoint),
            )
            write_markdown(
                second_path,
                meta,
                source_url,
                duration,
                second_segments,
                model_name,
                chapters=build_chapters(second_segments, window_seconds=chapter_window) if chapters_enabled else None,
                title_suffix="（下集）",
                part_range=(midpoint, duration),
            )
            output_path = first_path
            output_paths = (first_path, second_path)
        else:
            write_markdown(
                output_path,
                meta,
                source_url,
                duration,
                segments,
                model_name,
                chapters=build_chapters(segments, window_seconds=chapter_window) if chapters_enabled else None,
            )
            output_paths = (output_path,)

        if summary_mode:
            log("📝 脚本已完成转录；请让本地 Agent 基于全文稿生成摘要。")

        transcript_text = segments_to_index_text(segments)
        log(f"\n✅ 完成! 总耗时: {time.time() - t0:.1f}s")
        for path in output_paths:
            log(f"📄 输出: {path.resolve()}")
        log(f"📊 时长 {format_timestamp(duration)} | {len(segments)} 段 | "
            f"{sum(len(s[2]) for s in segments)} 字")

        return TranscribeResult(
            meta=meta,
            output_path=output_path,
            output_paths=output_paths,
            duration=duration,
            segments=segments,
            transcript_text=transcript_text,
            model=model_name,
        )

    finally:
        if settings.keep_audio:
            log(f"💾 保留临时文件: {workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)

# ============================================================
# RSS 订阅库 MVP
# ============================================================

@dataclass(frozen=True)
class FeedEpisode:
    guid: str
    title: str
    published_at: str | None
    description: str
    audio_url: str | None
    episode_url: str | None
    episode_no: str | None

def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def library_root(config: dict, override: str | None, config_path: Path | None = None) -> Path:
    """Resolve library_dir to an absolute path.

    - If library_dir is absolute or starts with ~ → use as-is (expanduser).
    - If library_dir is relative AND config_path is known → resolve relative to
      config_path.parent (i.e. the skill/ config directory). This makes the
      entire skill portable: copying it to another agent or machine just works.
    - If library_dir is relative and config_path is None → resolve relative to CWD
      (backward-compatible fallback).
    """
    raw = override or config_get(config, "library_dir", default="podcast_library")
    p = Path(raw).expanduser()
    if not p.is_absolute() and config_path is not None:
        return (config_path.parent / p).resolve()
    return p.resolve()

# ============================================================
# subscriptions.json 人类可读订阅清单
# ============================================================

def subscriptions_json_path(config_path: Path | None) -> Path:
    """subscriptions.json 与 config.json 同目录，如无 config 则为 cwd。"""
    if config_path:
        return config_path.parent / "subscriptions.json"
    return Path.cwd() / "subscriptions.json"

def load_subscriptions_json(path: Path) -> list[dict]:
    """只有文件不存在时才视作空清单，避免覆盖损坏的订阅。"""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"订阅清单无法解析，请先修复 {path}: {exc}") from None
    if not isinstance(data, list) or not all(
        isinstance(item, dict) and all(
            isinstance(item.get(key), str) and item[key].strip() for key in ("name", "rss_url")
        ) for item in data
    ):
        raise ValueError(f"订阅清单应为含 name 和 rss_url 的对象数组: {path}")
    return data

def save_subscriptions_json(path: Path, subs: list[dict]) -> None:
    """写入 subscriptions.json，人类可读格式（缩进 2，ensure_ascii=False）。"""
    temp = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False)
    tmp_path = Path(temp.name)
    try:
        with temp:
            json.dump(subs, temp, indent=2, ensure_ascii=False)
            temp.write("\n")
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)

def upsert_subscription_json(config_path: Path | None, name: str, rss_url: str, *, last_synced: str | None = None) -> None:
    """在 subscriptions.json 中添加或更新一条订阅记录。"""
    path = subscriptions_json_path(config_path)
    subs = load_subscriptions_json(path)
    now = utc_now_iso()
    for sub in subs:
        if sub.get("name") == name:
            sub["rss_url"] = rss_url
            if last_synced:
                sub["last_synced"] = last_synced
            sub["updated_at"] = now
            save_subscriptions_json(path, subs)
            return
    subs.append({
        "name": name,
        "rss_url": rss_url,
        "added_at": now,
        "last_synced": last_synced or "",
        "updated_at": now,
    })
    save_subscriptions_json(path, subs)

def open_library(root: Path) -> sqlite3.Connection:
    root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(root / "library.sqlite3")
    conn.row_factory = sqlite3.Row
    ensure_library_schema(conn)
    return conn

def ensure_library_schema(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            rss_url TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS episodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
            guid TEXT NOT NULL,
            title TEXT NOT NULL,
            published_at TEXT,
            description TEXT NOT NULL DEFAULT '',
            audio_url TEXT,
            episode_url TEXT,
            episode_no TEXT,
            status TEXT NOT NULL DEFAULT 'discovered',
            transcript_path TEXT,
            transcript_text TEXT NOT NULL DEFAULT '',
            duration_seconds REAL,
            model TEXT,
            indexed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(subscription_id, guid)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_episodes_subscription_published "
        "ON episodes(subscription_id, published_at DESC)"
    )
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS episode_fts "
            "USING fts5(title, description, transcript)"
        )
    except sqlite3.OperationalError as e:
        log(f"⚠️  SQLite FTS5 不可用,将使用普通文本搜索: {e}")
    conn.commit()

def _segment_chinese(text: str) -> str:
    """用 jieba 分词后空格拼接，让 FTS5 能索引中文词。

    非中文片段（英文/数字/标点）保持原样。
    """
    if not text or not _JIEBA_AVAILABLE:
        return text or ""

    # 按中文/非中文边界切分，非中文部分原样保留，中文部分分词
    parts: list[str] = []
    # 匹配连续中文或连续非中文
    for chunk in re.split(r"([一-鿿㐀-䶿]+)", text):
        if not chunk:
            continue
        if re.match(r"[一-鿿㐀-䶿]", chunk[0]):
            # 中文片段：jieba 分词后用空格连接
            words = jieba.cut(chunk)
            parts.append(" ".join(words))
        else:
            parts.append(chunk)
    return "".join(parts)


def upsert_episode_fts(
    conn: sqlite3.Connection,
    episode_id: int,
    title: str,
    description: str,
    transcript_text: str,
) -> None:
    try:
        conn.execute("DELETE FROM episode_fts WHERE rowid = ?", (episode_id,))
        conn.execute(
            "INSERT INTO episode_fts(rowid, title, description, transcript) VALUES (?, ?, ?, ?)",
            (
                episode_id,
                _segment_chinese(title),
                _segment_chinese(description),
                _segment_chinese(transcript_text),
            ),
        )
    except sqlite3.OperationalError:
        return

def fetch_text(url: str, *, timeout: int = 30) -> str:
    if urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("RSS 链接必须使用 HTTP 或 HTTPS")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; podcast-bridge/1.0)",
            "Accept": "application/rss+xml, application/xml, text/xml, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="ignore")

def local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag

def child_text(element: ET.Element | None, *names: str) -> str | None:
    if element is None:
        return None
    wanted = set(names)
    for child in list(element):
        if local_tag(child.tag) in wanted and child.text:
            text = child.text.strip()
            if text:
                return text
    return None

def strip_html(value: str | None) -> str:
    if not value:
        return ""
    text = re.sub(r"<[^>]+>", " ", value)
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()

def parse_feed_datetime(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")

def extract_episode_no(title: str) -> str | None:
    patterns = [
        r"第\s*([0-9]{1,5})\s*[期集]",
        r"(?i)\bep\.?\s*([0-9]{1,5})\b",
        r"(?i)\bvol\.?\s*([0-9]{1,5})\b",
        r"(?i)\bno\.?\s*([0-9]{1,5})\b",
        r"#\s*([0-9]{1,5})\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, title)
        if match:
            return match.group(1)
    return None

def first_audio_url(item: ET.Element) -> str | None:
    for child in list(item):
        tag = local_tag(child.tag)
        if tag == "enclosure" and child.attrib.get("url"):
            content_type = child.attrib.get("type", "")
            if not content_type or content_type.startswith("audio/"):
                return child.attrib["url"].strip()
        if tag == "content" and child.attrib.get("url"):
            content_type = child.attrib.get("type", "")
            medium = child.attrib.get("medium", "")
            if content_type.startswith("audio/") or medium == "audio":
                return child.attrib["url"].strip()
        if tag == "link" and child.attrib.get("href"):
            rel = child.attrib.get("rel", "")
            content_type = child.attrib.get("type", "")
            if rel == "enclosure" or content_type.startswith("audio/"):
                return child.attrib["href"].strip()
    return None

def first_episode_url(item: ET.Element) -> str | None:
    rss_link = child_text(item, "link")
    if rss_link:
        return rss_link
    guid = child_text(item, "guid", "id")
    if guid and guid.startswith(("http://", "https://")):
        return guid
    for child in list(item):
        if local_tag(child.tag) == "link" and child.attrib.get("href"):
            rel = child.attrib.get("rel", "alternate")
            if rel in {"alternate", ""}:
                return child.attrib["href"].strip()
    return None

def parse_rss_feed(xml_text: str) -> tuple[str | None, list[FeedEpisode]]:
    if re.match(r"(?i)^[\s\ufeff]*<(?:!doctype\s+html|html\b)", xml_text):
        raise ValueError("订阅源返回了 HTML 网页，请检查 RSS 地址或网络访问限制。")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"RSS / Atom XML 解析失败: {exc}") from None
    if local_tag(root.tag).lower() not in {"rss", "rdf", "feed"}:
        raise ValueError("返回的 XML 不是 RSS 或 Atom 订阅源，请核对链接。")
    channel = next((node for node in root.iter() if local_tag(node.tag) == "channel"), None)
    podcast_title = child_text(channel, "title") if channel is not None else child_text(root, "title")

    raw_items = [node for node in root.iter() if local_tag(node.tag) == "item"]
    if not raw_items:
        raw_items = [node for node in root.iter() if local_tag(node.tag) == "entry"]

    episodes: list[FeedEpisode] = []
    for item in raw_items:
        title = child_text(item, "title") or "未命名单集"
        published_at = parse_feed_datetime(child_text(item, "pubDate", "published", "updated"))
        description = strip_html(child_text(item, "description", "summary", "encoded", "subtitle"))
        audio_url = first_audio_url(item)
        episode_url = first_episode_url(item)
        guid = child_text(item, "guid", "id") or episode_url or audio_url or title
        if len(guid) > 300:
            guid = hashlib.sha1(guid.encode("utf-8")).hexdigest()
        episodes.append(
            FeedEpisode(
                guid=guid,
                title=strip_html(title) or "未命名单集",
                published_at=published_at,
                description=description,
                audio_url=audio_url,
                episode_url=episode_url,
                episode_no=extract_episode_no(title),
            )
        )

    episodes.sort(key=lambda episode: episode.published_at or "", reverse=True)
    return podcast_title, episodes

def filter_feed_episodes(
    episodes: list[FeedEpisode],
    *,
    limit: int | None,
    days: int | None,
) -> list[FeedEpisode]:
    filtered = episodes
    if days is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        filtered = [
            episode for episode in filtered
            if episode.published_at is None
            or datetime.fromisoformat(episode.published_at) >= cutoff
        ]
    if limit is not None:
        filtered = filtered[:limit]
    return filtered

def get_subscription(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM subscriptions WHERE name = ?",
        (name,),
    ).fetchone()

def get_required_subscription(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    row = get_subscription(conn, name)
    if not row:
        raise RuntimeError(f"未找到 RSS 订阅: {name}。先运行: python transcribe.py rss add \"{name}\" \"<rss_url>\"")
    return row

def add_subscription(conn: sqlite3.Connection, name: str, rss_url: str) -> sqlite3.Row:
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO subscriptions(name, rss_url, created_at, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET
            rss_url = excluded.rss_url,
            updated_at = excluded.updated_at
        """,
        (name, rss_url, now, now),
    )
    return get_required_subscription(conn, name)

def sync_subscription(
    conn: sqlite3.Connection,
    subscription: sqlite3.Row,
    episodes: list[FeedEpisode],
) -> tuple[int, int]:
    new_count = 0
    updated_count = 0
    now = utc_now_iso()
    for episode in episodes:
        existing = conn.execute(
            "SELECT id FROM episodes WHERE subscription_id = ? AND guid = ?",
            (subscription["id"], episode.guid),
        ).fetchone()
        if existing:
            updated_count += 1
        else:
            new_count += 1
        conn.execute(
            """
            INSERT INTO episodes(
                subscription_id, guid, title, published_at, description,
                audio_url, episode_url, episode_no, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'discovered', ?, ?)
            ON CONFLICT(subscription_id, guid) DO UPDATE SET
                title = excluded.title,
                published_at = excluded.published_at,
                description = excluded.description,
                audio_url = COALESCE(excluded.audio_url, episodes.audio_url),
                episode_url = COALESCE(excluded.episode_url, episodes.episode_url),
                episode_no = excluded.episode_no,
                updated_at = excluded.updated_at
            """,
            (
                subscription["id"],
                episode.guid,
                episode.title,
                episode.published_at,
                episode.description,
                episode.audio_url,
                episode.episode_url,
                episode.episode_no,
                now,
                now,
            ),
        )
    conn.execute(
        "UPDATE subscriptions SET updated_at = ? WHERE id = ?",
        (now, subscription["id"]),
    )
    return new_count, updated_count

def list_episodes(
    conn: sqlite3.Connection,
    subscription_id: int,
    *,
    days: int | None = None,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    params: list[object] = [subscription_id]
    where = ["subscription_id = ?"]
    if days is not None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        where.append("(published_at IS NULL OR published_at >= ?)")
        params.append(cutoff)
    sql = (
        "SELECT * FROM episodes WHERE "
        + " AND ".join(where)
        + " ORDER BY published_at IS NULL, published_at DESC, id DESC"
    )
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return list(conn.execute(sql, params))

def episode_label(row: sqlite3.Row) -> str:
    if row["episode_no"]:
        return str(row["episode_no"])
    return f"#{row['id']}"

def format_date(value: str | None) -> str:
    if not value:
        return "未知日期"
    return value[:10]

def find_episode_by_selector(
    conn: sqlite3.Connection,
    subscription_id: int,
    selector: str,
) -> sqlite3.Row | None:
    normalized = selector.strip()
    if normalized.startswith("#"):
        # A displayed #id must never resolve to another episode with that number.
        row_id = normalized[1:]
        if not row_id.isdecimal():
            return None
        return conn.execute(
            "SELECT * FROM episodes WHERE subscription_id = ? AND id = ?",
            (subscription_id, int(row_id)),
        ).fetchone()
    if not normalized:
        return None
    if normalized.isdigit():
        row = conn.execute(
            """
            SELECT * FROM episodes
            WHERE subscription_id = ? AND episode_no = ?
            ORDER BY published_at DESC, id DESC
            LIMIT 1
            """,
            (subscription_id, normalized),
        ).fetchone()
        if row:
            return row
        row = conn.execute(
            "SELECT * FROM episodes WHERE subscription_id = ? AND id = ?",
            (subscription_id, int(normalized)),
        ).fetchone()
        if row:
            return row
    return conn.execute(
        """
        SELECT * FROM episodes
        WHERE subscription_id = ? AND instr(guid, ?) = 1
        ORDER BY published_at DESC, id DESC
        LIMIT 1
        """,
        (subscription_id, normalized),
    ).fetchone()

def default_rss_transcript_path(root: Path, podcast_name: str, episode: sqlite3.Row) -> Path:
    date_part = format_date(episode["published_at"])
    label = episode_label(episode).lstrip("#")
    filename = f"{date_part}_{label}_{sanitize_filename(episode['title'])}.md"
    return root / "transcripts" / sanitize_filename(podcast_name) / filename

def update_episode_after_transcribe(
    conn: sqlite3.Connection,
    episode_id: int,
    result: TranscribeResult,
) -> None:
    now = utc_now_iso()
    conn.execute(
        """
        UPDATE episodes SET
            status = 'indexed',
            transcript_path = ?,
            transcript_text = ?,
            duration_seconds = ?,
            model = ?,
            indexed_at = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (
            str(result.output_path.resolve()),
            result.transcript_text,
            result.duration,
            result.model,
            now,
            now,
            episode_id,
        ),
    )
    row = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if row:
        upsert_episode_fts(conn, episode_id, row["title"], row["description"], row["transcript_text"])
    conn.commit()

def query_terms(query: str) -> list[str]:
    terms = [term.strip() for term in re.split(r"\s+", query) if term.strip()]
    if not terms:
        raise ValueError("请输入至少一个检索词")
    return terms

def matched_terms(text: str, terms: list[str]) -> list[str]:
    lowered = text.lower()
    return [term for term in terms if term.lower() in lowered]

def shorten_snippet(text: str, terms: list[str], width: int = 150) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= width:
        return compact
    lowered = compact.lower()
    hit_positions = [lowered.find(term.lower()) for term in terms if term and lowered.find(term.lower()) >= 0]
    center = hit_positions[0] if hit_positions else 0
    start = max(0, center - width // 3)
    end = min(len(compact), start + width)
    snippet = compact[start:end].strip()
    if start > 0:
        snippet = "..." + snippet
    if end < len(compact):
        snippet += "..."
    return snippet

def search_snippets(text: str, terms: list[str], limit: int = 2) -> list[str]:
    snippets: list[str] = []
    for line in text.splitlines():
        if matched_terms(line, terms):
            snippets.append(shorten_snippet(line, terms))
        if len(snippets) >= limit:
            break
    return snippets

def print_episode_rows(rows: list[sqlite3.Row]) -> None:
    for row in rows:
        status = "已入库" if row["status"] == "indexed" and row["transcript_text"] else "未转录"
        number = f" 第{row['episode_no']}期" if row["episode_no"] else ""
        print(f"[#{row['id']}]{number} {format_date(row['published_at'])} {status} {row['title']}")

def rss_add(args: argparse.Namespace, config: dict, config_path: Path | None = None) -> int:
    root = library_root(config, args.library_dir, config_path)
    if not args.name.strip() or urllib.parse.urlsplit(args.rss_url).scheme not in {"http", "https"}:
        raise ValueError("请提供节目名称和 HTTP 或 HTTPS 订阅地址。")
    with closing(open_library(root)) as conn, conn:
        subscription = add_subscription(conn, args.name, args.rss_url)
        upsert_subscription_json(config_path, args.name, args.rss_url)
    print(f"已添加 RSS: {subscription['name']}")
    print(f"库目录: {root.resolve()}")
    return 0

def sync_feed(
    conn: sqlite3.Connection,
    config_path: Path | None,
    name: str,
    *,
    limit: int,
    days: int | None = None,
    catalog_url: str | None = None,
) -> tuple[str | None, int, int] | None:
    """目录导入只做首次同步。优先保留用户在本地配置的 RSS 地址。"""
    existing = get_subscription(conn, name)
    if existing:
        if catalog_url and conn.execute(
            "SELECT 1 FROM episodes WHERE subscription_id = ? LIMIT 1", (existing["id"],)
        ).fetchone():
            return None
        url = existing["rss_url"]
    else:
        subs = load_subscriptions_json(subscriptions_json_path(config_path))
        url = next((item["rss_url"] for item in subs if item["name"] == name), catalog_url)
        if not url:
            raise RuntimeError(f"未找到订阅 {name}，请先用 rss add 或 rss add-from-feeds 添加。")

    log(f"🌐 读取 RSS: {name}")
    title, episodes = parse_rss_feed(fetch_text(url))
    selected = filter_feed_episodes(episodes, limit=limit, days=days)
    # Resolve the feed before creating a subscription. Roll back if writing JSON fails.
    with conn:
        subscription = existing or add_subscription(conn, name, url)
        added, updated = sync_subscription(conn, subscription, selected)
        upsert_subscription_json(config_path, name, url, last_synced=utc_now_iso())
    return title, added, updated


def rss_sync(args: argparse.Namespace, config: dict, config_path: Path | None = None) -> int:
    root = library_root(config, args.library_dir, config_path)
    with closing(open_library(root)) as conn:
        result = sync_feed(conn, config_path, args.name, limit=args.limit, days=args.days)
        assert result is not None  # Explicit sync always refreshes an existing feed.
        podcast_title, new_count, updated_count = result
    print(f"已同步: {args.name}")
    if podcast_title:
        print(f"RSS 标题: {podcast_title}")
    print(f"入库范围: {new_count + updated_count} 期")
    print(f"新增: {new_count} | 更新: {updated_count}")
    print(f"库目录: {root.resolve()}")
    return 0

def rss_list(args: argparse.Namespace, config: dict, config_path: Path | None = None) -> int:
    root = library_root(config, args.library_dir, config_path)
    with closing(open_library(root)) as conn:
        subscription = get_required_subscription(conn, args.name)
        rows = list_episodes(conn, subscription["id"], days=args.days, limit=args.limit)
    print(f"{args.name}: {len(rows)} 期")
    print_episode_rows(rows)
    return 0

def rss_subs(args: argparse.Namespace, config: dict, config_path: Path | None = None) -> int:
    """列出所有已订阅的播客（从 subscriptions.json 读取，同时补充 SQLite 里的信息）。"""
    root = library_root(config, args.library_dir, config_path)
    json_subs = load_subscriptions_json(subscriptions_json_path(config_path))

    # 从 SQLite 补充 episode 统计
    db_stats: dict[str, dict] = {}
    lib_path = root / "library.sqlite3"
    if lib_path.exists():
        conn = sqlite3.connect(lib_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("""
                SELECT s.name, s.rss_url, COUNT(e.id) AS total,
                       COUNT(CASE WHEN e.status = 'indexed' AND e.transcript_text != '' THEN 1 END) AS transcribed
                FROM subscriptions s LEFT JOIN episodes e ON e.subscription_id = s.id
                GROUP BY s.id ORDER BY s.name
            """).fetchall()
            for row in rows:
                db_stats[row["name"]] = dict(row)
        finally:
            conn.close()

    # 合并：以 json_subs 为主，补充 SQLite 中有但 json 没有的
    seen_names = set()
    all_subs = []
    for sub in json_subs:
        name = sub.get("name", "")
        seen_names.add(name)
        entry = {**sub}
        if name in db_stats:
            entry["rss_url"] = db_stats[name]["rss_url"]
            entry["episodes_total"] = db_stats[name]["total"]
            entry["episodes_transcribed"] = db_stats[name]["transcribed"]
        all_subs.append(entry)
    for name, info in db_stats.items():
        if name not in seen_names:
            all_subs.append({
                "name": name,
                "rss_url": info["rss_url"],
                "added_at": "",
                "last_synced": "",
                "episodes_total": info["total"],
                "episodes_transcribed": info["transcribed"],
            })

    if not all_subs:
        print("还没有添加任何 RSS 订阅。")
        print("使用: python transcribe.py rss add \"播客名\" \"<rss_url>\"")
        return 0

    print(f"共 {len(all_subs)} 个订阅:\n")
    for i, sub in enumerate(all_subs, 1):
        name = sub.get("name", "?")
        rss_url = sub.get("rss_url", "")
        added = sub.get("added_at", "")[:10] if sub.get("added_at") else ""
        synced = sub.get("last_synced", "")[:10] if sub.get("last_synced") else ""
        total = sub.get("episodes_total")
        transcribed = sub.get("episodes_transcribed")
        line = f"[{i}] {name}"
        if total is not None:
            line += f"  ({transcribed}/{total} 期已转录)"
        if added:
            line += f"  添加于 {added}"
        if synced:
            line += f"  最近同步 {synced}"
        print(line)
        print(f"    RSS: {rss_url}")
    return 0


def _load_feeds_catalog(feeds_dir: Path) -> list[dict]:
    """扫描 feeds 目录下的 *.json,返回所有条目(附带 _source_file 和 _category)."""
    all_entries: list[dict] = []
    # 支持 feeds_dir/feeds/ 子目录和 feeds_dir/ 直接放置两种结构
    json_files = sorted(feeds_dir.glob("*.json"))
    feeds_sub = feeds_dir / "feeds"
    if feeds_sub.is_dir():
        json_files = sorted(feeds_sub.glob("*.json"))

    for jf in json_files:
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for entry in data:
                    if entry.get("name") and entry.get("rss_url"):
                        entry["_source_file"] = jf.name
                        entry["_category"] = entry.get("category", jf.stem)
                        all_entries.append(entry)
        except (json.JSONDecodeError, OSError):
            pass
    return all_entries


def rss_browse_feeds(args: argparse.Namespace, config: dict, config_path: Path | None = None) -> int:
    """列出 feeds 目录下所有播客,按分类展示,标注已订阅/未订阅状态."""
    script_dir = Path(__file__).resolve().parent
    feeds_dir = Path(args.feeds_dir) if args.feeds_dir else script_dir / "podcast-bridge-feeds"

    if not feeds_dir.is_dir():
        print(f"未找到 feeds 目录: {feeds_dir}")
        return 1

    all_entries = _load_feeds_catalog(feeds_dir)
    if not all_entries:
        print(f"feeds 目录中没有播客: {feeds_dir}")
        return 1

    # 检查哪些已订阅
    root = library_root(config, args.library_dir, config_path)
    subscribed_names = {s["name"] for s in load_subscriptions_json(subscriptions_json_path(config_path))}
    if root.exists():
        with closing(open_library(root)) as conn:
            rows = conn.execute("SELECT name FROM subscriptions").fetchall()
            subscribed_names.update(r["name"] for r in rows)

    # 按分类分组
    categories: dict[str, list[dict]] = {}
    for entry in all_entries:
        cat = Path(entry["_source_file"]).stem
        categories.setdefault(cat, []).append(entry)

    total = len(all_entries)
    sub_count = 0
    unsub_count = 0

    for cat, entries in categories.items():
        print(f"\n--- {cat} ({len(entries)}) ---")
        for e in entries:
            name = e["name"]
            is_subbed = name in subscribed_names
            if is_subbed:
                sub_count += 1
                status = "[已订阅]"
            else:
                unsub_count += 1
                status = "[未订阅]"
            note = f"  {e.get('note', '')}" if e.get("note") else ""
            print(f"  {status} {name}{note}")

    print(f"\n共 {total} 个播客: {sub_count} 已订阅, {unsub_count} 未订阅")
    print(f"用 rss add-from-feeds \"播客名\" 选择订阅")
    return 0


def rss_add_from_feeds(args: argparse.Namespace, config: dict, config_path: Path | None = None) -> int:
    """从 feeds 目录中按名字挑选播客,加入订阅并同步."""
    script_dir = Path(__file__).resolve().parent
    feeds_dir = Path(args.feeds_dir) if args.feeds_dir else script_dir / "podcast-bridge-feeds"

    if not feeds_dir.is_dir():
        print(f"未找到 feeds 目录: {feeds_dir}")
        return 1

    all_entries = _load_feeds_catalog(feeds_dir)
    if not all_entries:
        print(f"feeds 目录中没有播客: {feeds_dir}")
        return 1

    target = args.name.strip().casefold()

    # 模糊匹配: 支持部分名字匹配
    matches = [e for e in all_entries if target == e["name"].casefold()]
    if not matches and target:
        matches = [e for e in all_entries if target in e["name"].casefold()]
    if not matches:
        print(f"未找到匹配的播客: {target}")
        print("可用播客:")
        for e in all_entries:
            print(f"  {e['name']} ({e.get('_category', '?')})")
        return 1

    if len(matches) > 1:
        print(f"找到多个匹配:")
        for i, m in enumerate(matches, 1):
            note = f"  {m.get('note', '')}" if m.get("note") else ""
            print(f"  [{i}] {m['name']} ({m.get('_category', '?')}){note}")
        print(f"\n请用更精确的名字,例如: rss add-from-feeds \"{matches[0]['name']}\"")
        return 1

    entry = matches[0]
    name = entry["name"]
    root = library_root(config, args.library_dir, config_path)
    with closing(open_library(root)) as conn:
        result = sync_feed(conn, config_path, name, limit=args.limit, catalog_url=entry["rss_url"])
    if result is None:
        print(f"已订阅: {name}，可用 rss sync 刷新。")
        return 0
    print(f"已同步: {name}")
    print(f"分类: {Path(entry['_source_file']).stem}")
    print(f"入库: {result[1]} 期")
    print(f"库目录: {root.resolve()}")
    return 0


def rss_sync_feeds(args: argparse.Namespace, config: dict, config_path: Path | None = None) -> int:
    """扫描 podcast-bridge-feeds/*.json,批量添加未入库的播客并同步。需要 --all 或 --category 指定范围。"""
    # 确定 feeds 目录位置
    script_dir = Path(__file__).resolve().parent
    feeds_dir = Path(args.feeds_dir) if args.feeds_dir else script_dir / "podcast-bridge-feeds"

    if not feeds_dir.is_dir():
        print(f"未找到 feeds 目录: {feeds_dir}")
        print(f"请创建 {feeds_dir} 目录并在其中放置分类 JSON 文件。")
        return 1

    all_entries = _load_feeds_catalog(feeds_dir)
    if not all_entries:
        print(f"feeds 目录中没有播客: {feeds_dir}")
        return 1

    # 按 --all / --category 过滤
    category_filter = getattr(args, "category", None)
    import_all = getattr(args, "all", False)

    if not import_all and not category_filter:
        print("请指定导入范围:")
        print(f"  --all          导入全部 {len(all_entries)} 个播客")
        print(f"  --category AI  只导入指定分类")
        print(f"  rss browse-feeds  先看看有哪些可选")
        return 1

    if category_filter:
        filtered = [
            e for e in all_entries
            if category_filter.casefold() in {Path(e["_source_file"]).stem.casefold(), e["_category"].casefold()}
        ]
        if not filtered:
            cats = sorted({Path(e["_source_file"]).stem for e in all_entries})
            print(f"分类 '{category_filter}' 没有匹配的播客")
            print(f"可用分类: {', '.join(cats)}")
            return 1
        all_entries = filtered
        print(f"按分类 '{category_filter}' 过滤,共 {len(all_entries)} 个播客\n")
    else:
        print(f"全部导入,共 {len(all_entries)} 个播客\n")

    root = library_root(config, args.library_dir, config_path)
    synced = skipped = failed = 0
    with closing(open_library(root)) as conn:
        for entry in all_entries:
            name = entry["name"]
            try:
                result = sync_feed(conn, config_path, name, limit=args.limit, catalog_url=entry["rss_url"])
                if result is None:
                    skipped += 1
                    continue
                synced += 1
                print(f"  已同步: {name} ({result[1]} 期)")
            except Exception as e:
                print(f"  失败: {name} ({e})")
                failed += 1

    print(f"\n汇总: 同步 {synced} 个, 跳过 {skipped} 个(已存在), 失败 {failed} 个")
    print(f"库目录: {root.resolve()}")
    return 1 if failed else 0

def rss_transcribe(args: argparse.Namespace, config: dict, config_path: Path | None) -> int:
    root = library_root(config, args.library_dir, config_path)
    settings = build_settings(args, config)

    with closing(open_library(root)) as conn:
        subscription = get_required_subscription(conn, args.name)
        episode = find_episode_by_selector(conn, subscription["id"], args.selector)
        if not episode:
            raise RuntimeError(f"未找到单集: {args.selector}")
        if (episode["status"] == "indexed" and episode["transcript_path"]
                and episode["transcript_text"].strip() and not args.force):
            cached = Path(episode["transcript_path"])
            paths = [cached]
            if cached.stem.endswith("_上集") and cached.is_file():
                # A regular episode title can also end in "_上集".
                with cached.open(encoding="utf-8") as f:
                    if "- **片段**:" in f.read(2048):
                        paths.append(cached.with_name(cached.stem.removesuffix("_上集") + "_下集" + cached.suffix))
            if not all(p.is_file() for p in paths):
                raise RuntimeError("数据库中有全文记录，但找不到对应稿件。请检查文件路径，或用 --force 重新转录。")
            print(f"已转录: [#{episode['id']}] {episode['title']}")
            for path in paths:
                print(path)
            return 0
        if not episode["audio_url"]:
            raise RuntimeError(f"这期 RSS 没有 audio enclosure,无法转录: {episode['title']}")
        if not args.skip_preflight:
            run_preflight(settings, config_path, None, args.summary)

        output_path = Path(args.output) if args.output else default_rss_transcript_path(root, subscription["name"], episode)
        source_url = episode["episode_url"] or episode["audio_url"]
        meta = EpisodeMeta(
            title=episode["title"],
            audio_url=episode["audio_url"],
            podcast=subscription["name"],
        )
        result = transcribe_episode(
            settings,
            source_url,
            preflight_meta=meta,
            output_path=output_path,
            summary_mode=args.summary,
            chapters_enabled=args.chapters,
            chapter_window=args.chapter_window,
            clean=args.clean,
        )
        update_episode_after_transcribe(conn, episode["id"], result)

    for path in result.output_paths:
        print(path.resolve())
    return 0

def rss_search(args: argparse.Namespace, config: dict, config_path: Path | None = None) -> int:
    root = library_root(config, args.library_dir, config_path)
    terms = query_terms(args.query)
    if args.episodes < 1 or args.limit < 1:
        raise ValueError("--episodes 和 --limit 必须大于 0")
    with closing(open_library(root)) as conn:
        subscription = get_required_subscription(conn, args.name)
        rows = list_episodes(conn, subscription["id"], days=args.days, limit=args.episodes)

    full_searchable = [row for row in rows if row["transcript_text"]]
    meta_only = [row for row in rows if not row["transcript_text"]]
    full_hits: list[tuple[sqlite3.Row, list[str], list[str]]] = []
    meta_hits: list[tuple[sqlite3.Row, list[str], list[str]]] = []

    for row in rows:
        meta_text = f"{row['title']}\n{row['description']}"
        transcript_text = row["transcript_text"] or ""
        hits = matched_terms(transcript_text, terms)
        if hits:
            full_hits.append((row, hits, search_snippets(transcript_text, hits)))
        else:
            hits = matched_terms(meta_text, terms)
            if hits:
                meta_hits.append((row, hits, search_snippets(meta_text, terms, limit=1)))

    print(f"我检查了 {args.name} 的 {len(rows)} 期。")
    if args.days:
        print(f"时间范围: 最近 {args.days} 天")
    print(f"全文可搜索: {len(full_searchable)} 期")
    print(f"仅标题/简介可搜索: {len(meta_only)} 期")
    print(f"检索词: {', '.join(terms)}")
    print("")

    if full_hits:
        print(f"在已转录全文里找到 {len(full_hits)} 期:")
        for row, hits, snippets in full_hits[:args.limit]:
            print("")
            print(f"[#{row['id']}] {row['title']}")
            print(f"发布时间: {format_date(row['published_at'])}")
            print(f"命中: {', '.join(hits)}")
            if row["transcript_path"]:
                print(f"全文: {row['transcript_path']}")
            for snippet in snippets:
                print(f"片段: {snippet}")
    else:
        print("在已转录全文里没有找到命中。")

    if meta_hits:
        remaining = max(0, args.limit - len(full_hits))
        print("")
        print(f"仅标题/简介命中: {len(meta_hits)} 期")
        for row, hits, snippets in meta_hits[:remaining]:
            status = "已转录，正文未命中" if row["transcript_text"] else "未转录"
            print(f"- [#{row['id']}] {format_date(row['published_at'])} {row['title']} ({status}，命中: {', '.join(hits)})")
            for snippet in snippets:
                print(f"  简介: {snippet}")

    if len(full_hits) + len(meta_hits) > args.limit:
        print(f"仅显示前 {args.limit} 条，可增大 --limit 查看更多。")
    return 0

def add_asr_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--asr-provider", choices=ASR_PROVIDERS,
                        help="识别引擎，默认必剪 bcut；local 只在本机识别")
    parser.add_argument("--fallback-local", action=argparse.BooleanOptionalAction, default=None,
                        help="必剪请求失败后用本机模型完成未处理的分片，默认关闭")
    parser.add_argument("--whisper-model", help="本地模型名（默认 small）或已下载的模型目录")
    parser.add_argument("--whisper-language", help="本地语音语言，如 zh、en，默认 auto 自动检测")


def rss_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python transcribe.py rss",
        description="RSS 订阅入库、选择转录和本地搜索",
    )
    parser.add_argument("--config", default=None, help="配置文件路径")
    parser.add_argument("--library-dir", default=None, help="播客库目录,默认读取 config.library_dir 或 ./podcast_library")
    subparsers = parser.add_subparsers(dest="command", required=True)

    add_parser = subparsers.add_parser("add", help="添加或更新 RSS 订阅")
    add_parser.add_argument("name", help="订阅名称,如: 日谈公园")
    add_parser.add_argument("rss_url", help="RSS 链接")

    sync_parser = subparsers.add_parser("sync", help="读取 RSS 并把单集元数据入库")
    sync_parser.add_argument("name", help="订阅名称")
    sync_parser.add_argument("--limit", type=int, default=50, help="最多读取多少期,默认 50")
    sync_parser.add_argument("--days", type=int, default=None, help="只同步最近 N 天")

    list_parser = subparsers.add_parser("list", help="列出已入库单集")
    list_parser.add_argument("name", help="订阅名称")
    list_parser.add_argument("--limit", type=int, default=20, help="最多显示多少期,默认 20")
    list_parser.add_argument("--days", type=int, default=None, help="只显示最近 N 天")

    transcribe_parser = subparsers.add_parser("transcribe", help="选择一期 RSS 单集转录并入库")
    transcribe_parser.add_argument("name", help="订阅名称")
    transcribe_parser.add_argument("selector", help="期号、列表里的 #id 或 guid 前缀")
    transcribe_parser.add_argument("--force", action="store_true", help="已转录时强制重新转录")
    transcribe_parser.add_argument("--skip-preflight", action="store_true", help="跳过启动前自检")
    transcribe_parser.add_argument("--output", "-o", default=None, help="输出 Markdown 路径")
    transcribe_parser.add_argument("--segment-seconds", type=int, default=None,
                                   help=f"分段时长(秒),默认 {DEFAULT_SEGMENT_SECONDS}")
    add_asr_options(transcribe_parser)
    transcribe_parser.add_argument("--free-asr-chunk-minutes", type=int, default=None,
                                   help=f"免费 ASR 长音频切片分钟数,默认 {DEFAULT_FREE_ASR_CHUNK_MINUTES}")
    transcribe_parser.add_argument("--free-asr-overlap-seconds", type=int, default=None,
                                   help=f"免费 ASR 切片重叠秒数,默认 {DEFAULT_FREE_ASR_OVERLAP_SECONDS}")
    transcribe_parser.add_argument("--free-asr-workers", type=int, default=None,
                                   help=f"免费 ASR 分片并发数,默认 {DEFAULT_FREE_ASR_WORKERS}")
    transcribe_parser.add_argument("--long-audio-threshold-minutes", type=int, default=None,
                                   help=f"Enable long-audio pre-split above this many minutes, default {DEFAULT_LONG_AUDIO_THRESHOLD_MINUTES}; 0 disables")
    transcribe_parser.add_argument("--long-audio-parts", type=int, default=None,
                                   help=f"Split very long audio into this many large parts before ASR, default {DEFAULT_LONG_AUDIO_PARTS}; 0 uses minutes")
    transcribe_parser.add_argument("--long-audio-part-minutes", type=int, default=None,
                                   help=f"Long-audio pre-split part length in minutes, default {DEFAULT_LONG_AUDIO_PART_MINUTES}")
    transcribe_parser.add_argument("--long-audio-overlap-seconds", type=int, default=None,
                                   help=f"Long-audio pre-split overlap seconds, default {DEFAULT_LONG_AUDIO_OVERLAP_SECONDS}")
    transcribe_parser.add_argument("--audio-bitrate", default=None,
                                   help=f"转码后的音频码率,默认 {AUDIO_BITRATE}")
    transcribe_parser.add_argument("--keep-audio", action=argparse.BooleanOptionalAction,
                                   default=None, help="保留临时音频文件")
    transcribe_parser.add_argument("--clean", action=argparse.BooleanOptionalAction,
                                   default=True, help="转录后做术语纠错和基础清洗")
    transcribe_parser.add_argument("--chapters", action="store_true", help="在全文稿中写入自动章节")
    transcribe_parser.add_argument("--chapter-window", type=int, default=300,
                                   help="自动章节的时间窗口秒数,默认 300")
    transcribe_parser.add_argument("--summary", nargs="?", const="brief", choices=SUMMARY_MODES,
                                   default=None, help="兼容旧参数: 只表示期望总结风格,摘要由本地 Agent 基于全文生成")

    search_parser = subparsers.add_parser("search", help="分别列出正文命中与仅标题/简介命中")
    search_parser.add_argument("name", help="订阅名称")
    search_parser.add_argument("query", help="搜索词,多个词用空格分隔")
    search_parser.add_argument("--days", type=int, default=None, help="只搜索最近 N 天")
    search_parser.add_argument("--episodes", type=int, default=50, help="最多扫描最近多少期,默认 50")
    search_parser.add_argument("--limit", type=int, default=20, help="最多展示多少条命中,默认 20")

    subs_parser = subparsers.add_parser("subs", help="列出所有已订阅的播客")
    subs_parser.add_argument("--library-dir", default=argparse.SUPPRESS, help="播客库目录")

    sync_feeds_parser = subparsers.add_parser("sync-feeds", help="批量从 podcast-bridge-feeds 导入并同步(需 --all 或 --category)")
    sync_feeds_parser.add_argument("--feeds-dir", default=None, help="podcast-bridge-feeds 目录路径,默认 transcribe.py 同级的 podcast-bridge-feeds/")
    sync_feeds_parser.add_argument("--limit", type=int, default=50, help="每个播客同步多少期,默认 50")
    sync_feeds_parser.add_argument("--all", action="store_true", help="导入全部播客")
    sync_feeds_parser.add_argument("--category", default=None, help="只导入指定分类,如 AI, tech-business")
    sync_feeds_parser.add_argument("--library-dir", default=argparse.SUPPRESS, help="播客库目录")

    browse_feeds_parser = subparsers.add_parser("browse-feeds", help="浏览 feeds 目录下所有可选播客")
    browse_feeds_parser.add_argument("--feeds-dir", default=None, help="podcast-bridge-feeds 目录路径")
    browse_feeds_parser.add_argument("--library-dir", default=argparse.SUPPRESS, help="播客库目录")

    add_from_feeds_parser = subparsers.add_parser("add-from-feeds", help="从 feeds 中选择一个播客订阅")
    add_from_feeds_parser.add_argument("name", help="播客名(支持模糊匹配)")
    add_from_feeds_parser.add_argument("--feeds-dir", default=None, help="podcast-bridge-feeds 目录路径")
    add_from_feeds_parser.add_argument("--limit", type=int, default=50, help="同步多少期,默认 50")
    add_from_feeds_parser.add_argument("--library-dir", default=argparse.SUPPRESS, help="播客库目录")

    args = parser.parse_args(argv)
    try:
        config, config_path = load_config(args.config)
        if config_path:
            log(f"⚙️  配置文件: {config_path.resolve()}")
        if args.command == "add":
            return rss_add(args, config, config_path)
        if args.command == "sync":
            return rss_sync(args, config, config_path)
        if args.command == "list":
            return rss_list(args, config, config_path)
        if args.command == "subs":
            return rss_subs(args, config, config_path)
        if args.command == "sync-feeds":
            return rss_sync_feeds(args, config, config_path)
        if args.command == "browse-feeds":
            return rss_browse_feeds(args, config, config_path)
        if args.command == "add-from-feeds":
            return rss_add_from_feeds(args, config, config_path)
        if args.command == "transcribe":
            return rss_transcribe(args, config, config_path)
        if args.command == "search":
            return rss_search(args, config, config_path)
        parser.error("未知 RSS 命令")
        return 2
    except Exception as e:
        log(f"❌ {e}")
        return 1

# ============================================================
# 主流程
# ============================================================

def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "rss":
        return rss_main(sys.argv[2:])

    parser = argparse.ArgumentParser(
        description="小宇宙播客 → Markdown 文字稿（默认必剪，可选本地 Whisper）",
    )
    parser.add_argument("url", nargs="?", help="小宇宙 episode 链接")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--init", action="store_true", help="按默认值生成 config.json 后退出")
    actions.add_argument("--prepare-local", action="store_true",
                         help="准备本地 Whisper 模型，用静音试跑并显示所用设备（CUDA 或 CPU）")
    parser.add_argument("--force", action="store_true",
                        help="配合 --init 覆盖已存在的配置文件")
    actions.add_argument("--preflight-only", action="store_true", help="只自检，不下载音频或模型")
    parser.add_argument("--skip-preflight", action="store_true",
                        help="跳过启动前自检")
    parser.add_argument("--config", default=None,
                        help="配置文件路径,默认自动读取 ./config.json 或脚本同目录 config.json")
    parser.add_argument("--output", "-o", default=None, help="输出文件路径")
    parser.add_argument("--segment-seconds", type=int, default=None,
                        help=f"分段时长(秒),默认 {DEFAULT_SEGMENT_SECONDS}")
    add_asr_options(parser)
    parser.add_argument("--free-asr-chunk-minutes", type=int, default=None,
                        help=f"免费 ASR 长音频切片分钟数,默认 {DEFAULT_FREE_ASR_CHUNK_MINUTES}")
    parser.add_argument("--free-asr-overlap-seconds", type=int, default=None,
                        help=f"免费 ASR 切片重叠秒数,默认 {DEFAULT_FREE_ASR_OVERLAP_SECONDS}")
    parser.add_argument("--free-asr-workers", type=int, default=None,
                        help=f"免费 ASR 分片并发数,默认 {DEFAULT_FREE_ASR_WORKERS}")
    parser.add_argument("--long-audio-threshold-minutes", type=int, default=None,
                        help=f"Enable long-audio pre-split above this many minutes, default {DEFAULT_LONG_AUDIO_THRESHOLD_MINUTES}; 0 disables")
    parser.add_argument("--long-audio-parts", type=int, default=None,
                        help=f"Split very long audio into this many large parts before ASR, default {DEFAULT_LONG_AUDIO_PARTS}; 0 uses minutes")
    parser.add_argument("--long-audio-part-minutes", type=int, default=None,
                        help=f"Long-audio pre-split part length in minutes, default {DEFAULT_LONG_AUDIO_PART_MINUTES}")
    parser.add_argument("--long-audio-overlap-seconds", type=int, default=None,
                        help=f"Long-audio pre-split overlap seconds, default {DEFAULT_LONG_AUDIO_OVERLAP_SECONDS}")
    parser.add_argument("--audio-bitrate", default=None,
                        help=f"转码后的音频码率,默认 {AUDIO_BITRATE}")
    parser.add_argument("--keep-audio", action=argparse.BooleanOptionalAction,
                        default=None, help="保留临时音频文件")
    parser.add_argument("--clean", action=argparse.BooleanOptionalAction,
                        default=True, help="转录后做术语纠错和基础清洗")
    parser.add_argument("--chapters", action="store_true",
                        help="在全文稿中写入自动章节")
    parser.add_argument("--chapter-window", type=int, default=300,
                        help="自动章节的时间窗口秒数,默认 300")
    parser.add_argument("--summary", nargs="?", const="brief", choices=SUMMARY_MODES,
                        default=None, help="兼容旧参数: 只表示期望总结风格,摘要由本地 Agent 基于全文生成")
    args = parser.parse_args()

    if args.init:
        return init_config(args.config, force=args.force)

    try:
        config, config_path = load_config(args.config)
        settings = build_settings(args, config)
    except Exception as e:
        log(f"❌ 配置错误: {e}")
        return 1

    if config_path:
        log(f"⚙️  配置文件: {config_path.resolve()}")

    if args.prepare_local:
        try:
            with closing(LocalWhisper(settings.whisper_model)) as model:
                model.transcribe(None)
        except Exception as exc:
            log(f"❌ {exc}")
            return 1
        log(f"✅ 本地模型已就绪（{model.device_label}），转录时可使用 --asr-provider local")
        return 0

    if args.preflight_only:
        try:
            run_preflight(settings, config_path, args.url, args.summary)
        except Exception as e:
            log(f"❌ {e}")
            return 1
        log("✅ 自检通过")
        return 0

    if not args.url:
        parser.error("缺少小宇宙 episode 链接。生成配置请用 --init。")

    preflight_meta: EpisodeMeta | None = None
    if not args.skip_preflight:
        try:
            preflight_meta = run_preflight(settings, config_path, args.url, args.summary)
        except Exception as e:
            log(f"❌ {e}")
            return 1

    try:
        result = transcribe_episode(
            settings,
            args.url,
            preflight_meta=preflight_meta,
            output_path=Path(settings.output) if settings.output else None,
            summary_mode=args.summary,
            chapters_enabled=args.chapters,
            chapter_window=args.chapter_window,
            clean=args.clean,
        )
        for path in result.output_paths:
            print(path.resolve())
        return 0

    except Exception as e:
        log(f"\n❌ 失败: {e}")
        return 1

if __name__ == "__main__":
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure") and not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    sys.exit(main())
