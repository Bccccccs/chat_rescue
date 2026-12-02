# Windows 媒体恢复：解决方案与运维手册

本手册回答两个问题：**看到某条跳过原因时该怎么办**，以及**改动完成后怎么验证没有退化**。技术原理与实测数据见 [技术报告](windows-media-recovery-report.md)。

---

## 1. 总览

一次完整的 Windows 媒体恢复分三段：

```
读取明文库 → 收集媒体（定位 / 校验 / 解码） → prepare（目标侧重加密） → 应用
   验证身份      跳过不可用项并计数            改写目标库与媒体目录
```

三条原则贯穿始终：

1. **不猜**：结构不匹配、方向冲突、密钥缺失，一律拒绝，不用默认值填补。
2. **不整体失败**：单条证据不足时跳过该条并计数，不放弃整个会话；但**文本的方向错误、身份冲突、哈希变化仍然硬失败**。
3. **可回滚**：任何写入前都保留原件与回执，`undo` 能还原。

---

## 2. 跳过原因对照表

以下原因会出现在预览的汇总里，含义与处置方式如下。

### 2.1 源侧内容不存在或不可用

| 原因码 | 含义 | 能否挽回 | 处置 |
| --- | --- | --- | --- |
| `source-file-missing` | 文件附件在本地不存在，或文件为 0 字节 | 有条件 | 在源账号的微信里重新下载该文件后重跑 |
| `source-media-missing` | 图片/视频只有缩略图，原图从未下载到本机 | 有条件 | 在源设备上点开原图等待下载完成，再重跑 |
| `source-resource-missing` | 消息在库里，但缺少对应的媒体资源关联行 | 基本不能 | 通常是源库不完整，只能接受跳过 |
| `source-file-mismatch` | 本地文件的内容与消息声明的 MD5 或大小不符 | 不能 | 文件可能被覆盖或损坏，跳过是正确行为 |
| `source-file-oversized` | 单个附件超过 256 MiB | 不能（当前版本） | 见 [3.1](#31-单文件上限) 调整上限后重跑 |

### 2.2 源侧结构或状态未适配

| 原因码 | 含义 | 能否挽回 | 处置 |
| --- | --- | --- | --- |
| `source-state-unsupported` | 消息的 `status` / `upload_status` 不在白名单内 | 多数可以 | 见 [3.2](#32-状态白名单)，需先验证语义再放宽 |
| `unsupported-format` | 容器已识别，但编码布局未适配（如 `wxgf`/HEIF、部分 TIFF/BMP、非标准视频） | 部分可以 | 缩略图通常可用；原图需要新增转换器 |

### 2.3 图片专有

| 原因码 | 含义 | 处置 |
| --- | --- | --- |
| `image-key-metadata-missing` | 本账号缺少该版本图片 DAT 的密钥元数据（`key_<code>_*.statistic`） | 先正常登录一次微信，让客户端生成元数据，再重跑 |
| `image-decryption-unverified` | 解密完成但结果无法唯一验证（尾部标记、容器头不符） | 多数是 `wxgf` 容器，属 2.2 类；确认密钥码后再判断 |
| `image-target-evidence-missing` | **目标账号**没有可核验的样本，无法安全地重加密 | 不会跳过，会直接失败。需要在目标账号正常收发几张图片后再试 |

### 2.4 语音专有

| 原因码 | 含义 |
| --- | --- |
| `voice-source-unavailable` | 语音行存在，但 `voice_data` 为空或无法通过容器校验 |
| `voice-target-unavailable` | 目标侧没有可核验的语音样本，不能复制编码参数 |

> **注意**：语音不是磁盘文件，而是 `db_storage/message/media_*.db` 里的 BLOB。在账号目录里找不到 `.silk` 文件是正常的，不代表语音丢失。

---

## 3. 关键参数与调优

全部集中在 `chat_rescue/attachments.py` 顶部与 `voice.py` 的常量区。

### 3.1 单文件上限

```python
MAX_FILE = 256 * 1024 * 1024          # 单文件 256 MiB
MAX_TOTAL = 8 * 1024 * 1024 * 1024    # 整个 bundle 8 GiB
```

- `MAX_FILE` 决定**单次读取的上限**，也是内存占用的上界。提高到 512 MiB 会让单个大文件的解码峰值翻倍，不建议在小内存机器上这么做。
- `MAX_TOTAL` 只约束目录占用。真实长会话可能达到 4 GB 量级，8 GiB 留了余量。
- 修改后提醒用户：**旧的预览不能用**，必须重新生成（能力标记会变）。

### 3.2 状态白名单

```python
WINDOWS_VOICE_STATUS = frozenset({0, 2, 3, 4, 5})
```

语音已放宽到 0/2/3/4/5；附件仍然只接受 `status=3 & upload_status=0`。

放宽附件白名单前必须验证三件事：

1. 该状态的消息在客户端 **能正常显示**；
2. 收发方向与 `real_sender_id` 一致（不能靠 `status` 反推方向）；
3. 该状态不会在客户端触发重新下载，导致恢复出的记录被覆盖。

建议先在几十条样本上验证，再全量放开。

### 3.3 并发

```python
CHUNK = 128
def worker_count():
    return max(1, min(8, os.cpu_count() or 1))
```

- `CHUNK` 控制每次提交给线程池的批大小。太小会增加调度开销，太大则内存峰值上升。
- 上限 8 是按"NVMe + 串行写入"的实测最优点。机械硬盘或网络盘上应下调到 2–4。
- 写入始终串行（payload 命名必须连续），所以增加线程只在读取/解码阶段有效。

---

## 4. 排错决策树

按报错文本定位。

```
报错
├── "Windows 语音库存在未适配表"
│     └── 新版微信又加了表。用 sqlite_master 导出表名与建表语句，
│         判断是否也属"无键、无关联"的水位类表，再决定是否扩充 guard。
│         不要直接放行。
│
├── "packed sender conflicts with message identity"
│     └── 非文本消息的方向冲突。正常情况下已被计数跳过；
│         若仍抛出，看 local_type 是否为 1（文本硬失败）。
│
├── "文件附件缺少大小或MD5"
│     └── 真实元数据损坏。回查该 server_id 的 xml_file，
│         确认 size 与 md5 是否都为空；不要靠文件名猜。
│
├── "附件bundle超过NGiB限制"
│     └── 提高 MAX_TOTAL，或分批处理会话。
│
├── "读取附件期间文件改变"
│     └── 打包时微信在写同目录。完全退出微信后重跑。
│
├── "附件跳过原因或能力无效"
│     └── 预览是旧版本生成的。重新生成预览，不要复用旧 bundle。
│
└── 卡住超过 5 分钟且 payload 数为 0
      └── 用 faulthandler 抓栈：
         python -X faulthandler -c "import faulthandler;faulthandler.dump_traceback_later(20,repeat=True);..."
         若停在 read_file，检查是否又引入了按最大长度读取。
```

---

## 5. 验证清单

### 5.1 改动提交前

```bash
cd chat_rescue
python -m py_compile chat_rescue/attachments.py chat_rescue/voice.py \
                       chat_rescue/media.py chat_rescue/workflow.py \
                       chat_rescue/replacement.py chat_rescue/runtime.py

cd tests
python -m unittest discover -s . -p "test_attachments.py" -t .
python -m unittest discover -s . -p "test_voice.py" -t .
python -m unittest discover -s . -p "test_workflow.py" -t .
python -m unittest discover -s . -p "test_replacement.py" -t .
python -m unittest discover -s . -p "test_sync.py" -t .
```

本次基线：**98 项通过，33 项因缺少真实库跳过**。

### 5.2 性能改动必须做等价性验证

只测"更快"是不够的，必须证明**产物没变**：

1. 串行跑一次，记录 `manifest.json` 的 SHA-256 与全部 payload 的 SHA-256；
2. 并发跑一次，逐项比较；
3. 任一项不同即为**回归**，不是"优化"。

本次结果：`b6fa84b7…` 在优化前、读优化后、并发版三次运行中完全一致。

### 5.3 端到端应用前

- 预览的三个数字必须与磁盘实际一致：消息数、各媒体数、跳过数；
- 目标账号目录的总文件数应等于"原有 + 新增"，差额只应来自同名覆盖；
- 应用前**完全退出微信**（托盘也要退），确认无 `Weixin.exe` 残留；
- 应用后打开会话核对：消息数、收发方向、图片能否点开、语音能否播放。

---

## 6. 三个常见误判

### 6.1 "为什么导出有七八个 G，装进去只有两个 G"

**不是丢了。** 任务目录与微信账号目录是两个东西：

| 目录 | 量级 | 内容 |
| --- | --- | --- |
| `%LOCALAPPDATA%\ChatRescue\Desktop\jobs\<id>` | 十几 GB | `routing-stages`（分片重建中间产物）、`attachment-candidates`（回滚用的加密副本）、`recovered-plain`（解密中间库） |
| 微信账号目录 | 2–3 GB | 最终结果：`db_storage` + `msg/attach` + `msg/video` + `msg/file` |

中间过程会把同一份数据存好几遍。**只有账号目录才是结果**，迁移电脑时也只搬它。

### 6.2 "文件附件数量少了几个"

微信存文件附件的路径是 `msg/file/<月份>/<原文件名>`，**同名同月只能放一份**。源账号本身就只有最后那一版（重新下载会覆盖）。工具按现存文件复制，不会额外丢失。

### 6.3 "语音目录是空的"

见 2.4。语音是 BLOB，不是文件。

---

## 7. 回退

- 应用前保留的 `assets/originals` 是回滚依据，删除后无法 `undo`；
- `undo-result.json` 存在即表示可回退；
- 迁移到新电脑时，先整目录改名备份（如 `..._7e46` → `..._7e46.bak-YYYYMMDD`），确认可用后再删备份。

---

## 8. 提交检查单

准备提 PR 时逐项确认：

- [ ] 六个文件均通过 `py_compile`
- [ ] 相关单测全绿，跳过项都是"缺真实库"而非失败
- [ ] 性能改动附带串行/并发产物哈希一致的证据
- [ ] 新增的跳过原因已加入 `unavailable` 白名单与预览汇总
- [ ] 修改了语料能力标记（capabilities）时，明确提示旧预览不可复用
- [ ] 文档不含真实 wxid、路径、会话内容
- [ ] CHANGELOG 与 README 已同步
