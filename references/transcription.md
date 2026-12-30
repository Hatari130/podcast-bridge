# Transcription Workflow

Use this reference when the user wants an episode converted to a transcript or when an RSS episode has been selected for transcription.

## Preconditions

Check the local runtime when needed:

```bash
ffmpeg -version
ffprobe -version
python --version
```

Install missing `ffmpeg` with the platform package manager: Windows `winget install Gyan.FFmpeg`, macOS `brew install ffmpeg`, Ubuntu `apt install ffmpeg`.

## Configuration

The configuration file is optional. To write the built-in defaults once, run

```bash
python transcribe.py --init
```

Default transcription uses BcutASR and needs no API key.

Command-line arguments override `config.json`, which overrides built-in defaults. The current directory is checked before the script directory. Use an explicit configuration path for a separate library.

## Preflight

```bash
python transcribe.py --preflight-only "<episode-url>"
```

Preflight checks `ffmpeg`, `ffprobe`, provider configuration and, when a URL is supplied, episode page parsing. It does not download audio or models, upload audio or test cloud availability.

## Local transcription and recovery

Use `--asr-provider local` to transcribe with [faster-whisper](https://github.com/SYSTRAN/faster-whisper) without uploading audio. Fetching the episode page, feed and audio still requires network access.

```bash
python -m pip install "faster-whisper>=1.1,<2"
python transcribe.py --prepare-local --whisper-model small
```

`--prepare-local` runs inference on a short silent sample and reports the device used. `--preflight-only` skips model loading. A model name may require a first download from Hugging Face. To avoid that download, set `--whisper-model` to a complete local CTranslate2 Whisper model directory. The same model choice applies to preparation and transcription, so repeat the option or save `whisper_model` in `config.json`.

Both local mode and local recovery after a Bcut failure automatically use NVIDIA CUDA when available, preferring FP16. Otherwise they use CPU INT8. For GPU acceleration, check the driver and the cuBLAS and cuDNN versions in the [faster-whisper GPU guide](https://github.com/SYSTRAN/faster-whisper#gpu). If CUDA model loading or inference fails, the script keeps completed chunks, retries the current chunk on CPU and uses CPU for the rest of the episode without further uploads.

```bash
python transcribe.py "<episode-url>" --asr-provider local --whisper-language zh --chapters
python transcribe.py rss transcribe "<podcast-name>" "#12" --asr-provider local --chapters
```

For local-first operation, set `"asr_provider": "local"` in `config.json`. Use `"asr_provider": "bcut"` with `"fallback_local": true` only when the user accepts cloud processing. Prepare the local model before relying on fallback.

When fallback is enabled and Bcut encounters HTTP 412 or 429, an API error or a network error, the current run keeps successful chunks and processes the rest locally in sequence. Some audio may already have reached Bcut. The setting does not enable resuming a previous run or switching to Jianying.

## Direct Episode Transcription

Use chapters by default:

```bash
python transcribe.py "<episode-url>" --chapters
```

Use plain transcription only when the user explicitly does not want chapters:

```bash
python transcribe.py "<episode-url>"
```

Bcut and Jianying send audio to the selected cloud provider. Use Jianying only if the user chooses it. It also sends a device identifier to the third-party signing service at `asrtools-update.bkfeng.top`.

```bash
python transcribe.py "<episode-url>" --asr-provider jianying --chapters
```

## RSS Episode Transcription

Use the quoted database ID shown in the listing. A bare number matches the published episode number first, then the database ID.

```bash
python transcribe.py rss transcribe "<podcast-name>" 541 --chapters
python transcribe.py rss transcribe "<podcast-name>" "#12" --chapters
```

## Common Parameters

| Parameter | Purpose |
|---|---|
| `--chapters` | Write automatic chapters into the transcript. |
| `--summary [mode]` | Compatibility/style hint for the Agent; does not create a summary file. |
| `--asr-provider` | `bcut` (default), `local` or `jianying`. |
| `--whisper-model` | Model name (default `small`, or `tiny` for a lighter option) or local model directory. |
| `--whisper-language` | Force a language such as `zh` for Chinese. Omit for auto-detection. The configuration key is `whisper_language`. |
| `--fallback-local` / `--no-fallback-local` | Enable or disable local recovery after a Bcut failure. Off by default. |
| `--segment-seconds N` | Target transcript paragraph length; default is about 30 seconds. |
| `--free-asr-chunk-minutes N` | Long-audio chunk size for free ASR; default is 10 minutes. |
| `--free-asr-overlap-seconds N` | Chunk overlap for free ASR; default is 10 seconds. |
| `--free-asr-workers N` | Bcut chunk concurrency defaults to 1. Existing `free_asr_workers` settings still apply. |
| `--long-audio-threshold-minutes N` | Pre-split audio longer than this before Bcut chunking; default is 240 minutes, `0` disables. |
| `--long-audio-parts N` | Split very long audio into this many large FFmpeg parts before ASR; default is 2. |
| `--long-audio-part-minutes N` | Fallback large FFmpeg part length when `--long-audio-parts 0`; default is 90 minutes. |
| `--long-audio-overlap-seconds N` | Overlap between large FFmpeg parts; default is 30 seconds. |
| `--clean` / `--no-clean` | Enable or disable terminology cleanup. |
| `--keep-audio` | Keep temporary audio files. |
| `--output PATH` | Set transcript output path. |
| `--config PATH` | Set config file path. |
| `--skip-preflight` | Skip preflight checks. |

## Output

Direct episode output is a Markdown transcript path chosen by `transcribe.py` or `--output`.
RSS transcript output is under `podcast_library/transcripts/`.

Report the generated path and any printed stats. If the user also requested a summary, read the transcript file before answering.
