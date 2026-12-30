# Troubleshooting

Use this reference when commands fail, output encoding breaks, or the user asks for current library state.

## Common Failures

| Symptom | Handling |
|---|---|
| Cannot extract audio URL | Confirm the input is an episode URL, not a podcast homepage. |
| Preflight fails | Follow the printed hints. Common causes are missing `ffmpeg` or `ffprobe`. |
| Bcut HTTP 412 or 429 | Stop sending requests. Wait before retrying or use [local transcription](transcription.md#local-transcription-and-recovery). Bcut defaults to one worker. Older configurations can override this, so check `free_asr_workers`. |
| Bcut timeout, API error or a failure partway through a long episode | Before starting a new run, prepare the local model and select `--asr-provider local`. If cloud upload is acceptable, `--asr-provider bcut --fallback-local` lets the same run finish missing chunks locally. |
| Missing local dependency | In the Python environment used to run the script, run `python -m pip install "faster-whisper>=1.1,<2"`. |
| Whisper model cannot load | Run `python transcribe.py --prepare-local --whisper-model small`. Check Hugging Face connectivity on first use or pass a complete local CTranslate2 model directory. Preflight alone does not load the model. |
| NVIDIA GPU present but the log shows CPU | Check the driver and [cuBLAS and cuDNN requirements](https://github.com/SYSTRAN/faster-whisper#gpu) for the installed CTranslate2 version. Run `python transcribe.py --prepare-local` with the same model to test inference and confirm the device. |
| CUDA fails during transcription | Let the script retry the current chunk on CPU. It keeps completed chunks and finishes this episode locally. If GPU memory ran out, free some GPU memory or select a smaller model for the next run. |
| JianYingASR timeout or failure | Retry later. Never switch to another cloud provider without the user's consent. |
| HTTP 429 | Rate limited; retry later. |
| `ffmpeg Invalid data` | Audio download may be incomplete; rerun. |
| iTunes cannot connect during bootstrap/add/upgrade | Confirm access to `itunes.apple.com`. |
| RSS error or HTML response | Check the source and network. Use `resolve_feeds.py search` to verify candidates and `rss add` to update the local subscription. |
| Windows GBK encoding error | Run Python with `-X utf8` or configure stdout as UTF-8 in the command. |

## Current State Queries

Do not rely on static docs for counts. Query current files:

```bash
python -X utf8 transcribe.py rss subs
python -X utf8 transcribe.py rss browse-feeds
```

Database path:

```text
podcast_library/library.sqlite3
```

Useful Python pattern for Windows:

```bash
python -X utf8 -c "import sys; sys.stdout.reconfigure(encoding='utf-8'); print('ok')"
```

## Known Limits

- Primary supported inputs are xiaoyuzhou episode links and standard RSS audio sources.
- RSS items without audio URLs can be stored as title/description metadata but cannot be transcribed.
- Transcription does not reliably identify speakers.
- Automatic chapters and summaries are first drafts; important content may need human review.
- Default ASR uses a non-official Bcut cloud interface. It is free and configuration-free, but may be affected by interface changes or rate limits.
- Local mode still downloads episode audio, and named models may need a download on first use. Bcut fallback may have uploaded audio before switching to local recognition.
- Long audio runtime depends on episode length, hardware, ASR provider, network and cloud limits.
