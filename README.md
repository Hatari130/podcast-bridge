<p align="center">
  <img src="assets/banner.svg" width="100%" alt="Podcast Bridge · 从声音到文字" />
</p>

<p align="center">
  <strong>把播客变成可检索的 Markdown 逐字稿</strong>
</p>

<p align="center">
  <a href="podcast-bridge.skill?raw=true"><strong>下载 Skill</strong></a> &nbsp;·&nbsp;
  <a href="#快速开始">命令行上手</a> &nbsp;·&nbsp;
  <a href="podcast-bridge-feeds/feeds">节目目录</a>
</p>

<table align="center" width="100%">
  <tr>
    <td width="320" align="center" valign="top">
      <br />
      <a href="#小宇宙单集"><img src="assets/episode.svg" width="44" alt="麦克风" /></a>
      <br /><br />
      <a href="#小宇宙单集"><strong>小宇宙单集</strong></a>
      <p><sub>生成带时间戳的逐字稿</sub></p>
    </td>
    <td width="320" align="center" valign="top">
      <br />
      <a href="#rss-检索"><img src="assets/search.svg" width="44" alt="搜索声波" /></a>
      <br /><br />
      <a href="#rss-检索"><strong>RSS 检索</strong></a>
      <p><sub>查找单集与原话出处</sub></p>
    </td>
    <td width="320" align="center" valign="top">
      <br />
      <a href="#agent-笔记"><img src="assets/notes.svg" width="44" alt="笔记" /></a>
      <br /><br />
      <a href="#agent-笔记"><strong>Agent 笔记</strong></a>
      <p><sub>整理要点与双链笔记</sub></p>
    </td>
  </tr>
</table>

## 快速开始

**用 AI 助手**　把这段话发给支持 [Skills](SKILL.md) 的助手。

```text
请安装 https://github.com/Hatari130/podcast-bridge
检查 Python 和 FFmpeg，然后查《硅谷101》最近 10 期里哪些提到了「数据库」。
先列出候选，等我选好再转录。
```

**用终端**　准备好 Python 3.10+ 和 Git 即可搜索节目。无需安装 pip 依赖或创建配置文件。

```bash
git clone https://github.com/Hatari130/podcast-bridge.git
cd podcast-bridge
python transcribe.py rss add-from-feeds "硅谷101" --limit 10
python transcribe.py rss search "硅谷101" "数据库" --episodes 10 --limit 3
```

> **第一次搜索**　新订阅的 10 期节目只查标题和简介，不下载或上传音频。选中一期转录后，再搜同一个词，正文命中时就会显示时间戳。

<details>
<summary><strong>转录前准备</strong>　安装 FFmpeg 和 ffprobe</summary>

按系统选择一条命令。安装后重新打开终端，回到仓库根目录。如果系统使用 `python3`，请把示例中的 `python` 换成 `python3`。

| 系统 | 安装命令 |
| --- | --- |
| Windows · winget | `winget install --id Gyan.FFmpeg -e` |
| macOS · Homebrew | `brew install ffmpeg` |
| Ubuntu / Debian | `sudo apt install ffmpeg` |

```bash
ffmpeg -version
ffprobe -version
python transcribe.py --preflight-only
```

自检会检查本机依赖和配置。带上小宇宙单集链接时，还会解析页面。自检不上传音频，也不测试云端识别服务。

</details>

也可以将完整的 `podcast-bridge/` 目录放入助手的技能目录，或在兼容客户端导入 [`.skill` 文件](podcast-bridge.skill)。免安装体验可使用 [Socialistic 第三方入口](https://socialistic.ai/zh/skill/podcast-bridge-30f58b?utm_source=github&utm_medium=readme&utm_campaign=20261209-audio-transcription&utm_content=hyperlink)，请先查看其数据处理说明。

> [!IMPORTANT]
> 默认使用必剪（`bcut`）云端识别，无需 API Key。请只处理有权上传的音频。若经常遇到 **HTTP 412 / 429**，或希望音频留在本机，建议使用[本地转录](#本地转录)。

## 本地转录

小宇宙单集和 RSS 选集都能用 [faster-whisper](https://github.com/SYSTRAN/faster-whisper) 在本机识别，无需上传音频。脚本自动检测 **NVIDIA CUDA**，可用时启用显卡加速（优先 FP16），否则使用 **CPU（INT8）**。

```bash
python -m pip install "faster-whisper>=1.1,<2"
python transcribe.py --prepare-local --whisper-model small
```

第二条命令用一小段静音试跑模型，日志会显示实际使用的 `CUDA` 或 `CPU`。`--preflight-only` 不加载模型。首次使用模型名时需要从 Hugging Face 下载模型，获取节目页面和音频仍需联网。

> [!TIP]
> **有 NVIDIA 显卡却显示 CPU？** 请按 [faster-whisper 的 GPU 指南](https://github.com/SYSTRAN/faster-whisper#gpu) 检查驱动及与 CTranslate2 版本匹配的 cuBLAS、cuDNN，再运行 `--prepare-local`。

准备好后，在转录命令末尾加 `--asr-provider local` 即可。下面的示例请换成你本机的单集 ID。

```bash
python transcribe.py rss transcribe "硅谷101" "#3" --asr-provider local --chapters
```

必剪失败后切到本地时也会自动选择设备。无论哪种方式，若 CUDA 加载模型或推理失败，脚本会保留已完成的分片，用 CPU 重试当前分片并处理本集余下内容，不再上传音频。

<details>
<summary><strong>设为默认，或在必剪失败时切到本地</strong></summary>

在仓库根目录新建 `config.json`，已有配置时合并以下字段。默认多语言模型为 `small`，可改为 `tiny` 或完整的本地模型目录。纯中文节目可加 `"whisper_language": "zh"`，省略时自动检测。

```json
{
  "asr_provider": "local",
  "whisper_model": "small"
}
```

想先用必剪，可改用 `"asr_provider": "bcut"` 和 `"fallback_local": true`，或在命令末尾加 `--asr-provider bcut --fallback-local`。请先按上面的步骤准备本地模型。

遇到 HTTP 412、429 或必剪接口、网络错误，脚本会停止向必剪发起新请求，保留本次已完成的分片，在本机依次处理剩余部分。此时部分音频可能已经上传。自动切到本地默认关闭，可用 `--no-fallback-local` 临时关闭配置中的选项。脚本不会自动切换到剪映。

</details>

## 小宇宙单集

已有单集链接，可以直接转录。把示例换成你的 `/episode/` 页面，先检查能否解析。

```bash
python transcribe.py --preflight-only "https://www.xiaoyuzhoufm.com/episode/6a2be5da43a22a695582ad20"
```

`-o` 指定输出文件，省略后会在当前目录用单集标题命名。下面的命令使用当前配置，默认上传到必剪。要在本机识别，请加 `--asr-provider local`。

```bash
python transcribe.py "https://www.xiaoyuzhoufm.com/episode/6a2be5da43a22a695582ad20" --chapters -o "访谈.md"
```

> **访谈.md** &nbsp;·&nbsp; 合成测试语音节选
>
> **[00:00 - 00:07]**　这是一段播客转录测试 今天我们来谈谈怎样用关键词搜索节目

`--chapters` 默认按约 5 分钟的时间窗口摘取原文作为章节标题。用 `--chapter-window 600` 可改为约 10 分钟。超过 4 小时的节目默认分成上、下两份稿件，保留原始时间戳。转录不区分说话人，引用前建议回听核对。

**直接转录的 Markdown 独立保存。** 想在本地库里搜索逐字稿，请从下面的 RSS 流程选集转录。

## RSS 检索

### 1. 找到想听的那一期

接着快速开始的例子，列出已同步的单集。已有订阅可用 `rss sync` 刷新。

```bash
python transcribe.py rss sync "硅谷101" --limit 50
python transcribe.py rss list "硅谷101" --limit 5
```

### 2. 按 ID 转录

假设列表里是 `[#3] … E263｜数据成为AI投资新焦点…`，就填 `"#3"`。请以你本机的实际列表为准，保留引号和井号。裸数字会优先匹配节目期号。

```bash
python transcribe.py rss transcribe "硅谷101" "#3" --chapters
```

终端会打印稿件路径。再次选择同一期会复用已有稿件，需要重新识别时加 `--force`。

### 3. 搜回原话

```bash
python transcribe.py rss search "硅谷101" "数据库 Agent" --days 90 --episodes 50 --limit 10
```

| 结果 | 如何理解 |
| --- | --- |
| **全文命中** | 逐字稿里找到了检索词，可以根据片段的时间戳回听。 |
| **仅标题或简介命中** | 节目信息里有这个词，可能还没转录，也可能正文没有命中。 |

搜索只查指定节目的本地记录。空格分隔的多个词命中任意一个即可。`--episodes` 控制扫描期数，默认 50 期。`--limit` 控制展示条数，优先显示正文命中。

<details>
<summary><strong>管理订阅</strong>　浏览节目目录或添加自己的 RSS</summary>

[AI](podcast-bridge-feeds/feeds/ai.json) · [科技商业](podcast-bridge-feeds/feeds/tech-business.json) · [人文社会](podcast-bridge-feeds/feeds/humanities-society.json) · [文化艺术](podcast-bridge-feeds/feeds/culture-art.json) · [健康](podcast-bridge-feeds/feeds/health.json)

```bash
python transcribe.py rss browse-feeds
python transcribe.py rss subs
python transcribe.py rss add "日谈公园" "https://anchor.fm/s/2389ed24/podcast/rss"
python transcribe.py rss sync "日谈公园" --limit 10
```

`rss add` 保存地址，同名时更新本地订阅。`rss add-from-feeds` 从目录选节目并执行首次同步。

</details>

<details>
<summary><strong>批量操作</strong>　按分类导入、检查订阅源和搜索新节目</summary>

```bash
# 预览全部订阅，不写文件
python podcast-bridge-feeds/import_feeds.py --all --dry-run

# 仅导入健康分类的订阅清单，再同步指定节目
python podcast-bridge-feeds/import_feeds.py --category health
python transcribe.py rss sync "Huberman Lab" --limit 10

# 批量同步分类，跳过已有单集的订阅
python transcribe.py rss sync-feeds --category health --limit 10

# 校验 RSS，再通过 Apple 搜索新节目
python podcast-bridge-feeds/resolve_feeds.py validate podcast-bridge-feeds/feeds/health.json
python podcast-bridge-feeds/resolve_feeds.py search "声动早咖啡" --country cn
```

核对全名后，可将新节目写入目录。

```bash
python podcast-bridge-feeds/resolve_feeds.py add "声动早咖啡" --category tech-business --country cn
```

`resolve_feeds.py bootstrap` 会联网查找另一批候选节目，首次使用无需执行。`add` 和 `bootstrap` 修改分类目录，`import_feeds.py` 合并订阅清单，`rss sync` 拉取单集。Apple 搜索需要访问 `itunes.apple.com`。

</details>

## Agent 笔记

把逐字稿交给助手，按用途选择一种整理方式。

| 我想要 | 可以这样说 |
| --- | --- |
| 快速回顾 | 用一句话概括本期主题，列出五个关键观点，每条标上时间戳。 |
| 深入理解 | 梳理嘉宾的论点、依据和分歧，再列出值得追问的问题。 |
| Obsidian 笔记 | 读完上下两份稿件，生成含属性、标签、双链和原话出处的 Markdown 笔记。 |

摘要由 Agent 阅读全文后撰写。`--summary` 只保留风格提示，脚本不会自动创建 `.summary.md`。产品和投资视角等更多格式见 [摘要指南](references/summarization.md)。

## 数据与配置

默认数据保存在以下位置。配置文件可选，运行 `python transcribe.py --init` 即可创建。

```text
podcast-bridge/
├── config.json             # 转录和存储设置
├── subscriptions.json      # 订阅地址与同步时间
└── podcast_library/
    ├── library.sqlite3     # 单集信息、全文和转录状态
    └── transcripts/        # 按节目整理的 Markdown 稿件
```

> [!TIP]
> **从旧版升级前**，先把 `config.json`、`subscriptions.json` 和整个 `podcast_library/` 备份到仓库外。旧版曾跟踪这些文件，新版已停止跟踪，升级后可以放回原位置。

<details>
<summary><strong>配置路径、临时音频与隐私</strong></summary>

脚本先找当前目录的 `config.json`，再找脚本同目录的配置。`library_dir` 的相对路径以配置文件所在目录为准，无配置时以当前目录为准。`subscriptions.json` 默认与配置文件放在一起。

```bash
python transcribe.py --init --config "./data/config.json"
python transcribe.py rss --config "./data/config.json" subs
```

- 临时音频默认在任务结束后删除。`--keep-audio` 会保留音频供排查。
- 选择 `--asr-provider jianying` 会把音频交给剪映，并向第三方签名服务 `asrtools-update.bkfeng.top` 发送设备标识。
- 本地订阅、数据库和稿件可能含有访问参数。分享前请检查来源链接，尤其是直接写入仓库根目录的稿件。

</details>

## 常见问题

<details>
<summary>小宇宙或 RSS 找不到音频地址</summary>

小宇宙请使用 `/episode/` 单集页。RSS 未提供音频地址时，只能保存和搜索标题、简介。

</details>

<details>
<summary>RSS 返回 HTML、403 或 402</summary>

核对 RSS 地址和访问条件。可用 `resolve_feeds.py search` 查找候选地址，确认后用 `rss add` 更新本地订阅。

</details>

<details>
<summary>必剪返回 HTTP 412、429 或转录超时</summary>

先暂停请求，稍后再试，或改用[本地转录](#本地转录)。必剪默认一次处理一个分片。已有配置中的 `free_asr_workers` 仍会生效，可用 `--free-asr-workers 1` 临时降低并发。

</details>

<details>
<summary>Windows 终端乱码</summary>

可试 `python -X utf8 transcribe.py rss subs`。

</details>

<details>
<summary>开发、测试与打包</summary>

```bash
python build_skill.py
python -m unittest discover -s tests -v
```

打包脚本按清单收录运行文件、文档、配图和五个公开分类。发布前请检查目录中是否有私密地址。离线测试使用临时目录和模拟响应，不调用云端识别。

</details>

---

<p align="center">
  <a href="references/transcription.md">转录参数</a> &nbsp;·&nbsp;
  <a href="references/rss-workflows.md">RSS 指南</a> &nbsp;·&nbsp;
  <a href="references/troubleshooting.md">排查指南</a> &nbsp;·&nbsp;
  <a href="references/project-layout.md">项目结构</a> &nbsp;·&nbsp;
  <a href="LICENSE">MIT 许可</a>
</p>
