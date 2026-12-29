# Troubleshooting

Use this reference when commands fail, output encoding breaks, or the user asks for current library state.

## Common Failures

| Symptom | Handling |
|---|---|
| Cannot extract audio URL | Confirm the input is an episode URL, not a podcast homepage. |
| Preflight fails | Follow the printed hints. Common causes are missing `ffmpeg` or `ffprobe`. |
| BcutASR timeout or failure | Retry later or reduce concurrency. Only switch services if the user selects a different provider. |
| BcutASR fails near the end of a 4h+ episode | Keep the default two-part long-audio pre-split enabled, or rerun with `--long-audio-parts 2 --free-asr-workers 1`. |
| JianYingASR timeout or failure | Retry later or switch to `--asr-provider bcut`. |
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
- Long audio runtime depends on episode length, ASR provider, network, and cloud limits.
