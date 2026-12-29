# Project layout

## Distributed files

- `SKILL.md` describes when to use the skill and how to report results.
- `transcribe.py` handles single episodes, RSS, SQLite and Markdown output.
- `podcast-bridge-feeds/feeds/*.json` contains the public catalog. Keep private RSS URLs out of these files.
- `podcast-bridge-feeds/import_feeds.py` merges selected catalog entries into the local subscription list.
- `podcast-bridge-feeds/resolve_feeds.py` looks up and checks feeds. It imports JSON utilities from `import_feeds.py` in the same directory.
- `references/` contains the transcription, RSS, summarization and troubleshooting guides.

## Local data

Back up `config.json`, `subscriptions.json` and `podcast_library/` outside the repository before upgrading an older checkout that tracks them. The current distribution excludes all three.

`config.json` is optional. Without a configuration file the current working directory determines where the list and library live. When using a configuration file, `subscriptions.json` sits next to it and a relative `library_dir` resolves from its parent directory. The library contains `library.sqlite3` and the `transcripts/` directory. Existing SQLite records can contain absolute transcript paths.

Direct episode output uses the working directory or the requested output path. It is separate from the RSS library.

## Repository only

Run `python -m unittest discover -s tests -v` for offline tests. Run `python build_skill.py` to refresh `podcast-bridge.skill` after editing distributed files. Check the file list in the build script when adding a new catalog or reference.
