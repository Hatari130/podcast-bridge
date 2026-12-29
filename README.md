# Podcast Bridge

从小宇宙链接生成带时间戳的 Markdown 逐字稿，或把 RSS 订阅建成一个能搜索的本地播客库。可以在终端直接用，也可以交给支持 [Agent Skills](SKILL.md) 的助手操作。

> “《硅谷101》最近哪几期聊了 AI？先找出候选，选中后再转录。最后把嘉宾的观点和对应时间戳整理成笔记。”

**先搜标题和简介，再转录想听的那一期。** 转录过的 RSS 单集会保留在本地，下次可以直接搜到原话。

[快速开始](#快速开始) · [转录小宇宙](#转录小宇宙) · [用 Agent 整理笔记](#用-agent-整理笔记) · [订阅管理](#订阅管理) · [常见问题](#常见问题)

## 快速开始

浏览目录、同步 RSS 和搜索本地库只需要 **Python 3.10+**，无需安装 pip 依赖。转录音频还需要 **FFmpeg 和 ffprobe**。

```bash
git clone https://github.com/Hatari130/podcast-bridge.git
cd podcast-bridge
python --version
python transcribe.py rss add-from-feeds "硅谷101" --limit 10
python transcribe.py rss list "硅谷101" --limit 5
python transcribe.py rss search "硅谷101" "AI" --limit 3
```

如果系统使用 `python3`，把下文的 `python` 换成 `python3`。命令均在仓库根目录运行。首次使用可以直接运行，配置文件和批量导入都是可选的。

到这里，你已经同步了最近 10 期的元数据，**没有下载或上传音频**。列表里的 `[#1]` 是本地 ID。搜索结果会列出可检索的全文数量，并把正文命中和仅标题、简介命中分开。

<details>
<summary>安装 FFmpeg 并检查转录环境</summary>

按系统选择一条安装命令。安装后重新打开终端，回到仓库目录。

| 系统 | 命令 |
| --- | --- |
| Windows（winget） | `winget install --id Gyan.FFmpeg -e` |
| macOS（Homebrew） | `brew install ffmpeg` |
| Ubuntu / Debian | `sudo apt install ffmpeg` |

```bash
ffmpeg -version
ffprobe -version
python transcribe.py --preflight-only
```

自检只检查本机依赖和配置。带上小宇宙单集链接时，还会尝试解析页面。自检不会把音频发给识别服务。

</details>

### 选一期转录

**转录会把音频发送给云端语音识别服务。** 默认使用必剪（`bcut`），无需自行填写 API Key。请只处理有权上传的内容。两个可选接口均属非官方接入，可能限流或变更。必剪失败时会停止，不会自动转发给其他服务。

从刚才的列表里选一期，把下面的 `"#1"` 换成它的实际 ID，保留引号。

```bash
python transcribe.py rss transcribe "硅谷101" "#1" --chapters
python transcribe.py rss search "硅谷101" "AI" --limit 3
```

终端会打印稿件路径。再次转录同一期会复用已有稿件，需要重新识别时加 `--force`。`"#12"` 指数据库 ID，裸数字 `12` 优先匹配节目期号。

## 转录小宇宙

已经有单集链接时，可以直接跳过订阅步骤。将示例地址替换成要处理的 `/episode/` 页面。

```bash
python transcribe.py --preflight-only "https://www.xiaoyuzhoufm.com/episode/6a2be5da43a22a695582ad20"
python transcribe.py "https://www.xiaoyuzhoufm.com/episode/6a2be5da43a22a695582ad20" --chapters -o "访谈.md"
```

省略 `-o` 时，稿件保存在当前目录，文件名来自单集标题。直接转录的稿件独立保存。需要用 `rss search` 检索时，请走上面的 RSS 选集流程。

**稿件示例**　以下片段来自一段合成测试语音。

```markdown
## 章节

- **00:00** 这是一段播客转录测试 今天我们来谈谈怎样用关键词搜索节目

---

**[00:00 - 00:07]** 这是一段播客转录测试 今天我们来谈谈怎样用关键词搜索节目
```

`--chapters` 默认按约 5 分钟的时间窗口摘取原文作为章节标题，可用 `--chapter-window 600` 改为约 10 分钟。超过 240 分钟的长节目默认输出 `_上集.md`、`_下集.md`，时间戳沿用原节目。识别结果不区分说话人，引用前建议回听核对。

## 用 Agent 整理笔记

把仓库链接交给支持 Skill 的助手，或将含有 `SKILL.md` 的完整 `podcast-bridge/` 目录放入助手的技能目录。支持导入 `.skill` 文件的客户端也可使用 [打包版](podcast-bridge.skill)。

可以直接把下面任意一句发给助手。

> 请安装 https://github.com/Hatari130/podcast-bridge ，检查 Python 和 FFmpeg。只浏览节目目录，先别添加订阅。

> 帮我查《硅谷101》近 90 天哪些单集提到大模型。列出查了多少期，区分正文和简介命中，不要批量转录。

> 读取这期的全部逐字稿，按 Obsidian 格式整理成 Markdown 笔记。每个要点都附上原文时间戳，分成上下集时两份都要读。

**摘要由 Agent 读完稿件后撰写。** 命令行的 `--summary` 只保留风格提示，不会自动生成 `.summary.md` 文件。可选风格见 [摘要指南](references/summarization.md)，包括速览、深度笔记、产品、投资和 Obsidian。

也可尝试 [Socialistic 提供的第三方在线入口](https://socialistic.ai/zh/skill/podcast-bridge-30f58b?utm_source=github&utm_medium=readme&utm_campaign=20261209-audio-transcription&utm_content=hyperlink)。使用前请查看该服务的数据处理说明，避免提交私密链接。

## 订阅管理

[节目目录](podcast-bridge-feeds/feeds) 覆盖 AI、科技商业、人文社会、文化艺术和健康。目录中的节目可按需添加。已有订阅用 `rss sync` 刷新。

```bash
python transcribe.py rss browse-feeds
python transcribe.py rss subs
python transcribe.py rss sync "硅谷101" --limit 50
python transcribe.py rss search "硅谷101" "AI 大模型" --days 90 --episodes 50 --limit 10
```

搜索在指定节目的本地记录中进行。空格分隔多个词，命中其中一个就算匹配。`--episodes` 控制扫描期数，默认 50 期。`--limit` 限制展示条数，正文命中优先。若搜索范围不够，先增加同步期数再扩大 `--episodes`。

### 已有 RSS 地址

```bash
python transcribe.py rss add "日谈公园" "https://anchor.fm/s/2389ed24/podcast/rss"
python transcribe.py rss sync "日谈公园" --limit 10
```

`rss add` 只保存地址，同名时会更新本地订阅地址。`rss add-from-feeds` 从目录选择节目并执行首次同步。

<details>
<summary>按分类导入、查找新节目和检查订阅源</summary>

分类名取自文件名，可选 `ai`、`tech-business`、`humanities-society`、`culture-art`、`health`。

```bash
# 预览，不写文件
python podcast-bridge-feeds/import_feeds.py --all --dry-run

# 仅导入订阅清单，再按需同步一个节目
python podcast-bridge-feeds/import_feeds.py --category health
python transcribe.py rss sync "Huberman Lab" --limit 10

# 批量添加指定分类并同步元数据，跳过已有单集的订阅
python transcribe.py rss sync-feeds --category health --limit 10

# 检查这个分类中的 RSS 是否能返回可识别的源
python podcast-bridge-feeds/resolve_feeds.py validate podcast-bridge-feeds/feeds/health.json

# 通过 Apple 搜索，核对节目全名后再写入本地目录
python podcast-bridge-feeds/resolve_feeds.py search "声动早咖啡" --country cn
python podcast-bridge-feeds/resolve_feeds.py add "声动早咖啡" --category tech-business --country cn
```

`resolve_feeds.py bootstrap` 会联网查找另一批候选节目，首次使用无需执行。`add` 和 `bootstrap` 修改分类目录，`import_feeds.py` 合并订阅清单，`rss sync` 才会拉取单集。Apple 搜索依赖 `itunes.apple.com`。更多操作见 [RSS 指南](references/rss-workflows.md)。

</details>

## 数据与配置

| 文件 | 用途 |
| --- | --- |
| `config.json` | 可选。运行 `python transcribe.py --init` 生成默认值。若已存在，直接编辑即可。 |
| `subscriptions.json` | 本地订阅地址与同步时间，默认和配置文件放在一起。 |
| `podcast_library/library.sqlite3` | RSS 单集信息、全文和转录状态。 |
| `podcast_library/transcripts/` | 按节目分目录存放的 Markdown 稿件。 |

> **旧版升级前请先备份** `config.json`、`subscriptions.json` 和整个 `podcast_library/` 到仓库外。旧版本曾将这些文件纳入 Git，新版已停止跟踪。升级后可以放回原位置，保留你的订阅和稿件。

脚本优先读取当前目录的 `config.json`，其次读取脚本同目录的配置。`library_dir` 的相对路径以配置文件所在目录为准，无配置时以当前目录为准。自定义配置可以这样用。

```bash
python transcribe.py --init --config "./data/config.json"
python transcribe.py rss --config "./data/config.json" subs
```

临时音频默认在任务结束后删除。`--keep-audio` 可以保留音频供排查。选择 `--asr-provider jianying` 会把音频交给剪映，并向第三方签名服务 `asrtools-update.bkfeng.top` 发送设备标识。更多参数见 [转录指南](references/transcription.md)。

本地订阅、数据库和稿件可能包含带访问参数的链接。分享稿件前请检查来源字段。直接输出到仓库根目录的 Markdown 文件需要自行保管。

## 常见问题

| 现象 | 处理方式 |
| --- | --- |
| 找不到音频地址 | 小宇宙请使用单集页。RSS 若未提供音频链接，只能保存和搜索标题、简介。 |
| RSS 返回 HTML、403 或 402 | 核对节目当前的 RSS 地址与访问条件。网页能打开不代表能读取 RSS。可用 `resolve_feeds.py search` 找候选地址，确认后用 `rss add` 更新。 |
| 转录超时或限流 | 稍后重试，或加 `--free-asr-workers 1` 降低并发。 |
| 只有标题和简介命中 | 先看搜索报告中的全文覆盖期数，再选中具体单集转录。 |
| Windows 终端乱码 | 尝试 `python -X utf8 transcribe.py rss subs`。 |

[排查指南](references/troubleshooting.md) · [项目结构](references/project-layout.md) · [MIT 许可](LICENSE)

<details>
<summary>开发与打包</summary>

```bash
python -m unittest discover -s tests -v
python build_skill.py
```

离线测试使用临时目录和模拟响应，不调用云端识别。打包脚本仅收录指定的运行文件、文档和五个分类目录文件。发布前请检查节目目录中是否包含私人订阅地址。

</details>
