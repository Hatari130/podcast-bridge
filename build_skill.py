"""Build a reproducible .skill ZIP containing only the files needed at runtime."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parent
FILES = (
    "SKILL.md", "README.md", "LICENSE", "requirements.txt", "transcribe.py",
    "assets/banner.svg", "assets/episode.svg", "assets/search.svg", "assets/notes.svg",
    "references/project-layout.md", "references/rss-workflows.md",
    "references/summarization.md", "references/transcription.md",
    "references/troubleshooting.md",
    "podcast-bridge-feeds/import_feeds.py", "podcast-bridge-feeds/resolve_feeds.py",
    "podcast-bridge-feeds/feeds/ai.json", "podcast-bridge-feeds/feeds/culture-art.json",
    "podcast-bridge-feeds/feeds/health.json", "podcast-bridge-feeds/feeds/humanities-society.json",
    "podcast-bridge-feeds/feeds/tech-business.json",
)


def build(output: Path) -> None:
    # Do not walk the working tree. It can contain private transcripts and subscriptions.
    files = {name: (ROOT / name).read_text(encoding="utf-8") for name in FILES}
    with ZipFile(output, "w") as archive:
        for name, content in files.items():
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content, compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    target = ROOT / "podcast-bridge.skill"
    build(target)
    print(target)
