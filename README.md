# Lovely Utils

`lovely_utils` 是一个 Python 工具包，主要用于处理 ROS（机器人操作系统）相关的功能，如从 ROS bag 文件中提取消息、消息保存、相机校准等。同时，还提供了视频处理和文件处理的功能，并支持命令行接口，方便用户调用。

---

## ✨ 功能概述

- **ROS Bag 消息提取**：从 ROS bag 文件中提取指定话题的消息，并保存到指定目录。
- **消息保存**：支持多种消息类型的保存，如图像消息保存为图片，其他消息保存为 JSON 文件。
- **相机校准**：支持针孔相机与棋盘格的相机内参标定。
- **视频处理**：支持视频帧提取、图像合并为视频，以及把视频音轨转成 MP3。
- **视频下载**：支持从 B 站按系列任务收集视频。任务目录保存目录库、封面和按哈希命名的成片，审核后再下载。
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

`--video` 可重复。传入文件就处理该文件；传入文件夹只扫这一层常见视频后缀，不进入子目录。每个视频的帧写到 `{save-dir}/{视频名}/`，文件名默认是 `{视频名}_{帧号}.jpg`。传入 `--prefix` 时改为 `{prefix}_{视频名}_{帧号}.jpg`。同一批里视频同名时，后一个目录为 `{视频名}_2`、`{视频名}_3`。解码遇到损坏的数据包时会跳过并继续；`--freq 1` 时，结果里会标出容器帧数和未能解码的帧数。抽完一个视频后会在该目录内去重，哈希用多线程计算。文件内容相同的只留最早一张；pHash 与任意一张已保留帧的距离不超过 `--phash-threshold`（默认 0）的也会删除。用 `--no-dedup` 可以关闭。留下的文件保持原来的帧序号。

文件名里的视频身份就是源文件名，抽帧不会再算视频哈希。下载得到的成片已经是 `{sha256}.mp4` 时，加上 `--prefix video` 会得到 `video_{sha256}_{帧号}.jpg`。源文件名不是 64 位哈希时，这个名字不会带上视频哈希。不同目录里同名视频的帧如果摊平到同一层，文件名仍可能撞名。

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

#### 按系列收集并下载

需要本机已安装 `ffmpeg`。一个系列任务维护一个目录，例如 `婴儿/`。目录里有 `catalog.sqlite` 保存视频和检索窗口，`covers/` 保存封面缩略图，`videos/` 保存成片。`--task` 直接传入这个文件夹：空文件夹会初始化，已有 `catalog.sqlite` 的任务目录会直接打开。视频按 `platform + video_id` 去重；成片按文件 SHA-256 命名为 `videos/{hash}.mp4`，相同内容只留一份。`has_download` 由 `videos/` 里是否存在对应哈希文件决定。初期下载品质固定为 `best`，成功后写入该行的 `quality`。

登录：先扫码，或在下载时加 `--login`。没有有效会话时会生成二维码，用手机 B 站 App 扫描确认。登录态默认保存在 `~/.config/lovely_utils/bilibili-cookies.txt`，也可以用 `--cookies` 或环境变量 `LOVELY_UTILS_BILIBILI_COOKIES` 指定路径。

```bash
lovely_utils download login
```

按 UP 主收集时，在检索页填写 UP 主名字，或在命令行传 `--up`。名字会先在 B 站用户搜索里定位账号；只有一个精确同名账号时直接收集，重名或没有精确匹配时列出候选，选定后再收。也可以直接传 mid 或空间链接。日期可空，不填就收集该 UP 的全部公开投稿；填写日期则只保留这段时间内的投稿。入库关键词写成 `UP 名字 #mid`，审核页可以按这个关键词筛选。再次收集同一 UP 且不限日期时，会先看投稿总数，数量没变就跳过。投稿列表翻页默认间隔 15 秒，会话会带上访客标识；每翻完一页就写入目录，中途被 `412` 拦住时已收到的视频会留下。当前 IP 刚被风控时，先停掉正在跑的收集，等几分钟再重试。登录后的 cookies 会更稳。

检索默认使用综合排序，并按自然月进行。如果某一页出现窗口外的发布时间，就当作日期过滤失效并重试；只有页面日期都在窗口内、并且达到约 1000 条上限时，才按日期对半拆开，最低拆到一天。首页重试后仍然越界时，这个窗口记为失败，不会按误报的上限拆开。一个关键词检索结束后，会把同月相邻的完成窗口合成一段再探测；如果合并后仍不到上限，就收成一个窗口，并去掉已经盖住的拆分记录。同一关键词的检索窗口保持互不重叠。再次收集时，先看请求区间和已有窗口的交集：对盖住这段的旧窗口按原日期探测条数，条数相同就跳过，条数变了就重搜这个旧窗口；然后只补还没覆盖的缺口。例如表里已有 `6.1-6.18`，这次收集 `6.3-6.20`，会先核对 `6.1-6.18`，再只检索 `6.19-6.20`。条数相同只说明接口现在报的数量没变，不保证里面的视频完全一样。少量遗漏和替换可以接受，核心目标是尽量多收集视频，同时避免为了核对内容而反复翻页。包含今天的窗口记为 `partial`，之后可以再跑。某一天仍然顶满上限时记为 `truncated`，当天后续结果放弃。检索请求会带上接近 Chrome 的请求头，并先访问首页和搜索页以保持同一会话。以后登录后，收集会自动带上本机 cookies。检索默认比较慢：翻页间隔 3 秒，两个时间窗之间 5 秒，两个关键词之间至少 8 秒。遇到 B 站 `412` 这类限流时，脚本会等待并重试当前请求，不会把后面的窗口直接打成失败。`collect` 只检索并写入视频链接和封面网址。封面再用 `covers` 命令下载到任务目录的 `covers/`。封面默认 2 路并发、间隔 1 秒，优先下载 CDN 的 `320×180` 缩小图，大约每张 10 KB。可以用 `--month 2026-10` 只补某一个月，方便先看效果再决定是否下载其余月份。

日常使用打开本地工作台即可。`--task` 传入任务文件夹，空文件夹和已有任务目录都可以。页面分成检索和审核两个子界面：检索页收集视频，先看当前任务日志，再看每次收集的记录，最后看最终完成的窗口。审核页用封面网格做筛选。打开工作台、进入审核页或一次收集结束后，会自动补缺少的封面，审核页只显示一行补封面状态，不显示补封面日志。补封面期间仍可审核；收集、下载和登录要等补封面结束。登录时点审核页的登录，再用手机 B 站 App 扫码。检索日志只显示在检索页，下载和登录日志只显示在审核页。每次收集都会写入开始时间、结束时间、关键词、日期范围、状态、新入库、总入库、搜索、跳过和失败数。工作台和命令行收集都会记。中途中断的记录会标成失败。

```bash
lovely_utils download app \
  --task 婴儿
```

检索页会标明当前平台是 B 站，并提示检索结果不稳定：接口条数可能变化或误报，日期过滤可能漏出窗口外视频，接口条数和入库条数不必相等。收集日志窗口加高，也可以拖动调整高度。检索记录按时间倒序列出每次收集。当前窗口只显示最终结果，不列出中间拆分过程。记录表和窗口表都显示平台。窗口表里还有关键词、日期窗口、状态、接口条数和入库条数。审核页用网格展示封面，可按月份、关键词和下载决定筛选，也可切换卡片大小。列表默认按 UP 主归组，同一作者内较新的视频在前；也可改回按发布时间排列。标题、BV 号和作者可以拖选复制。普通点击卡片会高亮这一张，方便回车打开原视频，但不会改变勾选。每张卡片封面上方有一整行选中栏，平时透明，鼠标移上去才显示，点这一行即可勾选。Shift 可连选一段，Ctrl 可跨图加减选择。支持全选本页或全选当前筛选。勾选后按 `Y` 或「下载」标成要下载，按 `N` 或「不下」标成不下载；单条和多条都只处理已勾选的卡片。缺封面会自动补，失败的封面下次打开工作台时再补。命令行 `covers` 仍可单独重跑。`Y` 下载，`N` 不下，`1-5` 打相关分，方向键切换，回车打开原视频。`is_download` 仍为空的条目不会下载。下次继续收集时，仍然传入同一个 `--task 婴儿`，脚本会加载已有记录，按已有窗口核对条数并只补缺口，并保留你改过的 `relevance`、`is_download` 和 `note`。`--search-delay`、`--cover-delay` 和 `--cover-workers` 仍可用于命令行。封面请求会走当前环境的代理。下得太快时容易失败，日志会区分限流和临时网络错误。收集时如果本机已有登录 cookies，会自动带上。

命令行入口仍然可用，便于重跑：

```bash
lovely_utils download collect \
  --task 婴儿 \
  --keyword 婴儿 \
  --from 2026-10-01 \
  --to 2026-10-31
lovely_utils download collect \
  --task 音乐 \
  --up 洛天依
lovely_utils download collect \
  --task 音乐 \
  --up 36081646 \
  --from 2026-10-01 \
  --to 2026-10-31
lovely_utils download covers \
  --task 婴儿 \
  --month 2026-10
lovely_utils download video \
  --task 婴儿
```

下载默认每个视频之间等待 10 秒，可用 `--download-delay` 调整。遇到限流或临时网络错误时，会等待并重试当前视频。成片先下到 `videos/.incoming/`，再按 SHA-256 放到 `videos/{hash}.mp4`。若该哈希文件已存在，会跳过或复用，不会再留一份。下载成功后回写 `hash`、`path`、`quality` 和 `downloaded_at`，并按文件夹更新 `has_download`。失败行会留下 `error`，下次再跑会重试。第一期收集只支持 B 站，目录里保留了 `platform` 列，便于以后加其他平台。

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
│       │   ├── task.py            # 任务目录
│       │   ├── store.py           # SQLite 目录存储
│       │   ├── files.py           # 视频哈希和落盘
│       │   ├── collect.py         # 按关键词或 UP 主收集并写入目录
│       │   ├── covers.py          # 封面下载和本地缓存
│       │   ├── jobs.py            # 工作台后台任务
│       │   ├── review.py          # 本地工作台和审核页
│       │   ├── pace.py            # 限速、等待和失败重试
│       │   ├── video_download.py  # 按审核结果下载成片并回写哈希
│       │   ├── cli.py             # 下载命令行
│       │   └── bilibili/          # B 站下载、关键词搜索、UP 主投稿、访客标识和浏览器请求头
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