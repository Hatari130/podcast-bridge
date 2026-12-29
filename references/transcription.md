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

Preflight checks `ffmpeg`, `ffprobe`, provider configuration and, when a URL is supplied, episode page parsing. It does not upload audio or test cloud availability.

## Direct Episode Transcription

Use chapters by default:

```bash
python transcribe.py "<episode-url>" --chapters
```

Use plain transcription only when the user explicitly does not want chapters:

```bash
python transcribe.py "<episode-url>"
```

Transcription sends audio to the selected cloud provider. A failed request stops processing. Use Jianying only if the user chooses it. It also sends a device identifier to the third-party signing service at `asrtools-update.bkfeng.top`.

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
| `--asr-provider` | ASR engine: `bcut` or `jianying`. |
| `--segment-seconds N` | Target transcript paragraph length; default is about 30 seconds. |
| `--free-asr-chunk-minutes N` | Long-audio chunk size for free ASR; default is 10 minutes. |
| `--free-asr-overlap-seconds N` | Chunk overlap for free ASR; default is 10 seconds. |
| `--free-asr-workers N` | Chunk transcription concurrency; default is 3. |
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
