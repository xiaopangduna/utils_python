# Lovely Utils

`lovely_utils` 是一个 Python 工具包，主要用于处理 ROS（机器人操作系统）相关的功能，如从 ROS bag 文件中提取消息、消息保存、相机校准等。同时，还提供了视频处理和文件处理的功能，并支持命令行接口，方便用户调用。

---

## ✨ 功能概述

- **ROS Bag 消息提取**：从 ROS bag 文件中提取指定话题的消息，并保存到指定目录。
- **消息保存**：支持多种消息类型的保存，如图像消息保存为图片，其他消息保存为 JSON 文件。
- **相机校准**：支持针孔相机与棋盘格的相机内参标定。
- **视频处理**：支持视频帧提取、图像合并为视频，以及把视频音轨转成 MP3。
- **视频下载**：支持从 B 站下载视频，后续可扩展其他平台。系列任务可以按关键词和日期收集到 Excel，人工筛选后再按表下载。
- **歌曲入库准备**：规范化歌名、人工审核、按总库去重，并给可入库的 MP3 / FLAC 补标签和歌词。
- **文件处理**：支持批量文件重命名和复制。

---

## 📦 安装

项目使用 [uv](https://docs.astral.sh/uv/) 管理 Python 版本、虚拟环境和依赖。需要 Python 3.12 或更高版本。

```bash
# 安装 uv：https://docs.astral.sh/uv/getting-started/installation/
uv sync
```

`uv sync` 会按 `uv.lock` 创建 `.venv` 并安装本包及依赖。之后用 `uv run` 运行命令，例如：

```bash
uv run lovely_utils --help
uv run pytest test/
```

---

## 🚀 使用方法

### 命令行接口（CLI）

安装后可直接通过 `lovely_utils` 命令使用。

#### 查看 ROS Bag 信息

```bash
lovely_utils rosbag info \
  --bag-paths /path/to/your.bag \
  --bag-paths /path/to/your.bag \
  --bag-folders /path/to/your_bag_folder \
  --typestore ros1_noetic
```

#### 提取 ROS Bag 消息

```bash
lovely_utils rosbag save \
  --bag-paths /path/to/your.bag \
  --bag-paths /path/to/your.bag \
  --bag-folders /path/to/your_bag_folder \
  --topics /camera/image_raw \
  --topics /camera/camera_info \
  --save-dir ./output
```

#### 生成 标定板 图案

```bash
lovely_utils camera calibration generate-board aruco-gridboard save \
  --dictionary DICT_6X6_250 \
  --cols 5 \
  --rows 7 \
  --marker-length-mm 30 \
  --marker-sep-mm 6 \
  --start-id 0 \
  --out-dir ./output \
  --margin-mm 10 \
  --dpi 127
```

```bash
lovely_utils camera calibration generate-board charuco-board save \
  --dictionary DICT_6X6_250 \
  --cols 4 \
  --rows 3 \
  --square-length-mm 20 \
  --marker-length-mm 12 \
  --out-dir ./output \
  --dpi 300
```

```bash
lovely_utils camera calibration generate-board april-board save \
  --dictionary t36h11 \
  --cols 6 \
  --rows 6 \
  --marker-length-mm 80 \
  --marker-sep-mm 24 \
  --start-id 0 \
  --rotation 2 \
  --symm-corners \
  --out-dir ./output
```

> 提示：PNG 在不同打印软件中物理尺寸可能不易控制，**推荐使用 PDF 输出**，以获得更稳定的标定板实际尺寸。

#### 从视频抽帧

`--video` 可重复。传入文件就处理该文件；传入文件夹只扫这一层常见视频后缀，不进入子目录。每个视频的帧写到 `{save-dir}/{视频名}/`，文件名默认是 `{视频名}_{帧号}.jpg`。传入 `--prefix` 时改为 `{prefix}_{帧号}.jpg`。同一批里视频同名时，后一个目录为 `{视频名}_2`、`{视频名}_3`。解码遇到损坏的数据包时会跳过并继续；`--freq 1` 时，结果里会标出容器帧数和未能解码的帧数。抽完一个视频后会在该目录内去重，哈希用多线程计算。文件内容相同的只留最早一张；pHash 与任意一张已保留帧的距离不超过 `--phash-threshold`（默认 0）的也会删除。用 `--no-dedup` 可以关闭。留下的文件保持原来的帧序号。

```bash
lovely_utils video extract-frames \
  --video /path/to/video.mp4 \
  --video /path/to/another.mp4 \
  --video /path/to/video_folder \
  --save-dir ./frames \
  --freq 5
```

#### 把视频转成 MP3

需要本机已安装 `ffmpeg`。`--video` 可重复，规则与抽帧相同：传入文件就处理该文件；传入文件夹只扫这一层常见视频后缀。只导出第一条音轨，画面和烧在画面上的歌词都会丢掉。输出文件名是 `{视频名}.mp3`。同一批里视频同名时，后一个文件为 `{视频名}_2.mp3`、`{视频名}_3.mp3`。`--quality` 是 LAME VBR，范围 0 到 9，默认 2，数字越小音质越好。目标文件已存在时默认失败，传入 `--overwrite` 才会覆盖。

```bash
lovely_utils video to-mp3 \
  --video /path/to/video.mp4 \
  --video /path/to/video_folder \
  --save-dir ./mp3
```

#### 下载 B 站视频

需要本机已安装 `ffmpeg`。`--url` 可重复。批量下载可以把链接写进文本文件，一行一个 URL，空行和 `#` 开头的注释会跳过，重复链接只保留第一次。`--url` 和 `--url-file` 可以一起用。`--quality` 可选 `best`、`4k`、`1080p`、`720p`、`480p`。

不登录下载：

```bash
lovely_utils download video \
  --url "https://www.bilibili.com/video/BV1v841147Cb" \
  --save-dir ./downloads \
  --quality best
```

```bash
lovely_utils download video \
  --url-file urls.txt \
  --save-dir ./downloads \
  --quality best
```

登录下载：先扫码，或在下载时加 `--login`。没有有效会话时会生成二维码，用手机 B 站 App 扫描确认。登录态默认保存在 `~/.config/lovely_utils/bilibili-cookies.txt`，也可以用 `--cookies` 或环境变量 `LOVELY_UTILS_BILIBILI_COOKIES` 指定路径。

```bash
lovely_utils download login

lovely_utils download video \
  --url "https://www.bilibili.com/video/BV1v841147Cb" \
  --save-dir ./downloads \
  --quality best \
  --login
```

#### 按系列收集并下载

一个系列任务维护一个目录，例如 `婴儿/`。目录里有 `catalog.sqlite` 保存视频和检索窗口，`covers/` 保存封面缩略图。`--task` 可以传目录，也可以传旧的 `婴儿.xlsx`；如果旁边还有旧工作簿，第一次打开时会导入 SQLite。旧的 `{任务名}.covers` 原图不会自动拷进任务目录，避免把几个 G 的封面重新占满磁盘。视频按 `platform + video_id` 去重。检索默认使用综合排序，并按自然月进行；如果某个窗口达到约 1000 条上限，就按日期对半拆开，最低拆到一天。同一关键词的检索窗口保持互不重叠。再次收集时，先看请求区间和已有窗口的交集：对盖住这段的旧窗口按原日期探测条数，条数相同就跳过，条数变了就重搜这个旧窗口；然后只补还没覆盖的缺口。例如表里已有 `6.1-6.18`，这次收集 `6.3-6.20`，会先核对 `6.1-6.18`，再只检索 `6.19-6.20`。条数相同只说明接口现在报的数量没变，不保证里面的视频完全一样。少量遗漏和替换可以接受，核心目标是尽量多收集视频，同时避免为了核对内容而反复翻页。包含今天的窗口记为 `partial`，之后可以再跑。某一天仍然顶满上限时记为 `truncated`，当天后续结果放弃。检索请求会带上接近 Chrome 的请求头，并先访问首页和搜索页以保持同一会话。以后登录后，收集会自动带上本机 cookies。检索默认比较慢：翻页间隔 3 秒，两个时间窗之间 5 秒，两个关键词之间至少 8 秒。遇到 B 站 `412` 这类限流时，脚本会等待并重试当前请求，不会把后面的窗口直接打成失败。`collect` 只检索并写入视频链接和封面网址。封面再用 `covers` 命令下载到任务目录的 `covers/`。封面默认 2 路并发、间隔 1 秒，优先下载 CDN 的 `320×180` 缩小图，大约每张 10 KB。可以用 `--month 2026-10` 只补某一个月，方便先看效果再决定是否下载其余月份。

```bash
lovely_utils download collect \
  --task 婴儿 \
  --keyword 婴儿 \
  --keyword 宝宝 \
  --from 2026-10-01 \
  --to 2026-10-31
```

收集完成后，再单独补封面，然后打开本地审核页：

```bash
lovely_utils download covers \
  --task 婴儿 \
  --month 2026-10
lovely_utils download review \
  --task 婴儿
```

审核页用网格展示封面，可按月份、关键词和保留状态筛选，也可切换卡片大小。`Y` 保留，`N` 排除，`1-5` 打相关分，方向键切换，回车打开原视频。尺寸对照页在 `/compare`。`keep` 仍为 `pending` 的条目不会下载。下次继续收集时，仍然传入同一个 `--task 婴儿`，脚本会加载已有记录，按已有窗口核对条数并只补缺口，并保留你改过的 `relevance`、`keep` 和 `note`。缺封面时再跑一次 `covers`。需要表格时可以 `lovely_utils download export --task 婴儿`。`--search-delay`、`--cover-delay` 和 `--cover-workers` 可以调整检索间隔、封面间隔和封面并发数。封面请求会走当前环境的代理。下得太快时容易失败，日志会区分限流和临时网络错误。收集时如果本机已有登录 cookies，会自动带上；也可以加 `--login` 先扫码。

```bash
lovely_utils download from-table \
  --task 婴儿 \
  --save-dir ./downloads/婴儿 \
  --quality best
```

下载默认每个视频之间等待 10 秒，可用 `--download-delay` 调整。遇到限流或临时网络错误时，会等待并重试当前视频。下载成功后会回写 `status`、`path` 和 `downloaded_at`。确认无法下载的行会留下 `error`，下次再跑会重试。原来的 `--url` / `--url-file` 仍然可用于临时下载。第一期收集只支持 B 站，表里保留了 `platform` 列，便于以后加其他平台。

#### 整理歌曲并准备入库

流程分三步，中间要人工改审核表。`--audio` 可重复；传入文件夹只扫这一层的 `.mp3` 和 `.flac`。多歌手会按拼音和字母排成固定顺序，避免同一首歌因为歌手对调被当成两首。默认总库是 `/mnt/e/A_All-File/0-娱乐类文件/Music/songs`，也可以传 `--library`，或设置环境变量 `LOVELY_UTILS_MUSIC_LIBRARY`。

```bash
# 1. 规范化歌名，生成审核表。此时不改音频文件。
lovely_utils audio normalize \
  --audio /path/to/song.mp3 \
  --audio /path/to/incoming_folder \
  --review ./review.csv
```

打开 `review.csv`，核对 `artist` 和 `title`，确认后把 `status` 改成 `approved`。

```bash
# 2. 用确认后的名字和总库、本批去重
lovely_utils audio dedup \
  --review ./review.csv \
  --library "/mnt/e/A_All-File/0-娱乐类文件/Music/songs"
```

检查 `dedup_status` 和 `keep`。`upgrade` 表示库里是 MP3、新文件是 FLAC，需要把 `keep` 改成 `yes` 或 `no`。

```bash
# 3. 只给 keep=yes 的歌补标签和内嵌歌词，输出到待入库目录
lovely_utils audio tag \
  --review ./review.csv \
  --save-dir ./ready-to-library
```

---

### Python 脚本调用

#### 提取 ROS Bag 消息--script/rosbag.py

---

## 📁 项目结构

```
utils_python/
├── script/
│   └── rosbag.py                  # CLI 脚本入口
├── src/
│   └── lovely_utils/
│       ├── ros/
│       │   ├── rosbag_reader.py   # ROS bag读取器
│       │   ├── message_saver.py   # 消息保存器
│       │   └── message_handler.py # 消息处理模块
│       ├── camera_calibration.py  # 相机标定工具
│       ├── video/
│       │   ├── video_processor.py # 视频处理工具
│       │   ├── audio_extractor.py # 视频音轨转 MP3
│       │   └── cli.py             # 视频命令行
│       ├── download/
│       │   ├── dispatcher.py      # 按 URL 选择平台
│       │   ├── catalog.py         # 系列任务的视频和检索记录
│       │   ├── task.py            # 任务目录和旧 Excel 导入
│       │   ├── store.py           # SQLite 目录存储
│       │   ├── workbook.py        # Excel 导入导出
│       │   ├── collect.py         # 按时间窗检索并写入目录
│       │   ├── covers.py          # 封面下载和本地缓存
│       │   ├── review.py          # 本地封面审核页
│       │   ├── pace.py            # 限速、等待和失败重试
│       │   ├── table_download.py  # 按审核表下载并回写状态
│       │   ├── cli.py             # 下载命令行
│       │   └── bilibili/          # B 站下载、搜索和浏览器请求头
│       ├── audio/
│       │   ├── filename.py        # 规范化歌名和歌手顺序
│       │   ├── library.py         # 总库去重
│       │   ├── workflow.py        # 审核、去重、打标签
│       │   └── cli.py             # 歌曲命令行
│       └── file_processor.py      # 文件处理工具
├── test/
│   └── ros/
│       ├── util.py
│       ├── test_rosbag_reader.py
│       ├── test_message_saver.py
│       └── test_message_handler.py
├── notebook/
│   ├── calibration_data/         # 标定数据
│   └── get_real_data.py
├── .vscode/
│   └── launch.json
├── .gitignore
├── pyproject.toml
├── uv.lock
└── requirements.txt
```

---

## ✅ 测试

使用 `pytest` 进行单元测试：

```bash
uv run pytest test/
```

## 🤝 贡献指南

欢迎贡献代码！请遵循以下流程：

1. Fork 仓库
2. 创建分支：`git checkout -b feature/your-feature-name`
3. 提交修改：`git commit -m 'Add some feature'`
4. 推送分支：`git push origin feature/your-feature-name`
5. 创建 Pull Request

---

png打印无法控制标定板的物理大小，用pdf更合适
## 📄 许可证

本项目基于 [MIT License](./LICENSE) 开源。