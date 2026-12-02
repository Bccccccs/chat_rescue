# Windows 4.2.x 单聊恢复：媒体打包性能与兼容性技术报告

> 对应改动：`attachments.py`、`voice.py`、`media.py`、`workflow.py`、`replacement.py`、`runtime.py`
> 验证环境：Windows x64 + 微信 4.2.0.53 + 单个 42 万条消息的真实单聊
> 结论：同一份数据，媒体打包耗时从 **246.0 s 降到 116.9 s（2.1×）**，产物 `manifest.json` 与全部 payload 的 SHA-256 **逐字节一致**。

---

## 摘要

本报告记录一次真实规模的 Windows 4.2.x 单聊恢复过程中遇到的 5 类阻断性缺陷和 5 类性能缺陷。所有结论都来自同一份真实数据上的实测，而非估算：源账号 64,330 个文件 / 19.69 GB，目标会话 42 万余条消息，需要打包语音 8,192 条、图片 8,998 张、视频 148 个、文件附件 112 个。

最重要的发现是：**在这个工作负载下，CPU 和加解密都不是瓶颈，每文件系统调用才是。** 一个 `read(MAX_FILE + 1)` 让 CPython 为每个文件提交 256 MiB 缓冲区，Windows 又会在提交时清零物理页，于是单次读取就把整个流程拖进十分钟级别；`chmod` 和 `mkdir` 各自在 Windows 上退化成近乎空转的高价操作，合计占到每文件处理时间的 78%。

第二个发现是**阻断性缺陷的分布**：新版微信新增的辅助表、非文本消息的打包方向冲突、以及单文件超限，都会以"整段会话失败"的形式爆发。它们的共性是——**证据不足 ≠ 数据损坏**，正确做法是跳过该条并计数，而不是中止整个任务。

---

## 1. 背景与目标

`chat_rescue` 的 Windows 链路做的是：读取保留方的明文库 → 按原生关联定位媒体本体 → 逐字节验证 → 转码/重加密 → 写入目标账号 → 生成可核对的预览与回执。

本次目标是在真实数据上完成一次 B → A 的单聊替换，并把语音、图片、视频、文件附件一并恢复。原有实现能跑通小样本，但在真实规模下暴露了两类问题：

1. **跑不完**：若干结构性差异直接抛异常，整个会话中止。
2. **跑得极慢**：一次预览生成逼近 25 分钟，其中绝大部分时间不在加解密上。

---

## 2. 环境与数据集

| 项 | 值 |
| --- | --- |
| 操作系统 | Windows x64 |
| 微信版本 | 4.2.0.53 |
| 运行时 | 内置 Python 3.14（需要 `compression.zstd`） |
| 加密库 | SQLCipher（`e_sqlcipher.dll`） |
| 源账号目录 | 64,330 文件 / 19.69 GB / 308 个会话 |
| 目标会话 | 420,716 条消息（重建后） |
| 待打包媒体 | 语音 8,192 / 图片 8,998 / 视频 148 / 文件 112 |
| 磁盘 | NVMe SSD，单线程顺序读 85 MB/s，8 线程 180 MB/s |

消息分布在多个 `message_*.db` 分片；媒体本体分布在 `msg/attach/<md5(peer)>/<YYYY-MM>/Img`、`msg/video/<YYYY-MM>`、`msg/file/<YYYY-MM>`。

> 报告中的账号、路径、会话对象一律以 A（目标）/ B（来源）表示，不包含任何真实标识。

---

## 3. 阻断性缺陷

这一类问题的共同表现是：任务在某个环节抛出 `ValueError`，整个会话的处理被放弃。五处修复分别对应"识别新结构""不猜方向""不伪造编号""区分缺失与超限""给出足够容量"。

### 3.1 语音库新增 `TimeStamp` 表导致整库拒绝

**现象**

语音收集阶段直接失败：

```
ValueError: Windows 语音库存在未适配表，拒绝猜测关联
```

**根因**

原实现用集合相等做白名单：

```python
if tables != {'VoiceInfo', 'Name2Id'}:
    raise ValueError('Windows 语音库存在未适配表，拒绝猜测关联')
```

微信 4.2 在 `media_*.db` 中新增了一张 `TimeStamp(timestamp INTEGER)`：单行、无主键、无外键，与 `VoiceInfo`、`Name2Id` 都没有关联。集合相等判断把它当成未知结构，整库被拒。

**修复**

抽出 `media.voice_table_guard(c)`，把"允许的表集合"从相等改为"允许的并集"，并对新增表做**形状级**校验，而不是直接放行：

- 表集合必须是 `{VoiceInfo, Name2Id}` 或 `{VoiceInfo, Name2Id, TimeStamp}`；
- `TimeStamp` 的建表语句不得含 `CHECK / COLLATE / GENERATED / REFERENCES / WITHOUT / STRICT / UNIQUE`；
- `PRAGMA table_info` 必须精确等于 `[(0, 'timestamp', 'INTEGER', 0, None, 0)]`；
- 不得有外键、索引、触发器；
- 行数必须为 0 或 1，且值为正整数。

任何一条不满足仍然硬拒绝。`TimeStamp` **只读不写**：语音行按 `svr_id` 定位，与这个水位表无关，改动它只会干扰客户端自己的同步记账。

**为什么不是"加个名字就放行"**

这张表没有键、没有关联，一旦它未来带约束或索引，含义就不再是"水位"，而可能是"同步游标"。形状校验让未知扩展仍然停在拒绝一侧，符合本工具"不猜结构"的一贯原则。

---

### 3.2 `packed_info_data` 与 `real_sender_id` 方向冲突

**现象**

重建会话时抛出：

```
ValueError: packed sender conflicts with message identity
```

整段会话中止。

**根因**

`flip_packed()` 在翻转收发方向时要求 `packed_info_data` 的字段 1（发送者）必须等于该行的 `real_sender_id`：

```python
if wire != 0 or value != old_sender:
    raise ValueError('packed sender conflicts with message identity')
```

在真实数据里，这个断言对**非文本应用消息**（观察到 `local_type=49` 的某些 subtype）不成立：打包块与 `real_sender_id` 描述的方向相反。此时无法唯一确定发送者。

但"无法确定方向"不等于"数据库损坏"。原实现把它和真正的矛盾混在一起，代价是整段会话失败。

**修复**

1. 引入专用异常 `PackedIdentityConflict(packed, expected, wire)`，把这类冲突从普通 `ValueError` 中分离；
2. 按类型分流：
   - **文本（`local_type=1`）仍然硬失败**——文本方向错误会直接改写语义，不能猜；
   - **其他类型跳过该条并计数**，按 `local_type` 汇总进 `excluded_identity_conflicts`，继续处理其余消息。

```python
except PackedIdentityConflict as error:
    if row['local_type'] == 1:
        raise ValueError(f'{error} (local_type=..., server_id=...)') from None
    kind = str(row['local_type'])
    excluded_identity[kind] = excluded_identity.get(kind, 0) + 1
    continue
```

计数会写进 `sync-plan.json` 与预览，**跳过是可见的**，不是静默丢弃。

---

### 3.3 缺失 `server_id` 的本地消息

**现象**

```
ValueError: a real positive server_id is required; no ID is fabricated
```

**根因**

部分本地消息从未拿到服务端编号（`server_id` 为空或非正）。重建后的会话用 `server_id` 做寻址，这类行无法被定位。

**修复**

只在**单会话重建模式**（`exclude_system_messages=True`）下把它们计入 `excluded_missing_server_id` 并跳过；其他模式保持不变，仍然硬失败。编号一律不伪造——伪造会导致目标库出现无法与服务端对应的行。

---

### 3.4 单文件超限被误报为"缺少大小或 MD5"

**现象**

```
ValueError: 文件附件缺少大小或MD5，不能只凭名字猜测
```

但回查源库，这些附件的大小和 MD5 都完整。

**根因**

`xml_file()` 把两个完全不同的判断合并在一个分支里：

```python
if not 0 < size or not re.fullmatch('[0-9a-f]{32}', md5):
    raise ValueError('文件附件缺少大小或MD5，不能只凭名字猜测')
if size > MAX_FILE:      # ← 与上面共用同一条错误路径
    raise ValueError('附件超过256MiB限制')
```

而调用方把所有 `ValueError` 都当作"元数据损坏"，于是中止。

**实测**

该会话 280 条文件附件消息，全部有合法 size + md5，其中 **3 条超过 256 MiB**：

| 字节数 | 内容类型 |
| --- | --- |
| 460,822,356 | 视频文件 |
| 355,473,262 | 视频文件 |
| 327,728,669 | 安装包 |

**修复**

拆成两个语义：

- 缺少/非法元数据 → 仍然是普通 `ValueError`（真实矛盾，必须停）；
- 超过 `MAX_FILE` → 抛 `MediaEvidenceError('source-file-oversized', ...)`，由 `collect()` 按"不可用"计数跳过。

`'source-file-oversized'` 同时加入 `unavailable` 白名单，确保预览里能看到这一类跳过。

---

### 3.5 附件 bundle 总容量上限过低

**现象**

```
ValueError: 附件bundle超过2GiB限制
```

**实测**

该会话的文件附件在限额内声明 2.86 GB，本地实际存在 204 个、合计 **2.16 GB**；再加约 1.7 GB 图片与视频，总量约 **3.9 GB**。原来的 `MAX_TOTAL = 2 GiB` 必然失败。

**修复**

- `MAX_TOTAL` 从 2 GiB 提到 **8 GiB**；
- 报错文本改为按常量计算，避免以后再出现"文案与实际值不符"：

```python
raise ValueError('附件bundle超过%dGiB限制' % (MAX_TOTAL // (1024 ** 3)))
```

- **单文件 `MAX_FILE` 保持 256 MiB 不变**。真正约束单次读取的是它，总量上限只影响目录占用。

---

## 4. 性能缺陷：三个每文件系统调用

这一节是本次优化的核心。基线是串行打包 11,235 条目 / 15,449 个 payload，耗时 **246.0 s**。拆解后发现瓶颈全部在"每文件一次"的系统调用上。

### 4.1 `read(MAX_FILE + 1)`：单次读取提交 256 MiB

**现象**

第一次端到端运行卡在打包第一阶段超过 10 分钟，payload 写入数为 0。用 `faulthandler.dump_traceback_later(20, repeat=True)` 抓栈，稳定停在：

```
attachments.py line 92 in read_file
```

**根因**

```python
with p.open('rb') as f:
    raw = f.read(MAX_FILE + 1)      # MAX_FILE = 256 MiB
```

CPython 会按请求长度分配缓冲区。请求 256 MiB + 1，操作系统就要提交 256 MiB 的物理页；Windows 在提交时**主动清零**这些页，即使文件只有几十 KB。于是每个文件都付出一次 256 MiB 的清零成本。

**实测对比**

| 写法 | 第一阶段耗时 | 处理量 |
| --- | --- | --- |
| `f.read(MAX_FILE + 1)` | > 10 min（未完成） | 0 payload |
| `f.read(size + 1)` | **126 s** | 22,266 文件 / 2.5 GB |

改法只有一行，语义反而更强——多读 1 字节正好用来检测"读取期间文件变大"：

```python
size = p.stat().st_size
with p.open('rb') as f:
    raw = f.read(size + 1)
if len(raw) != size:
    raise ValueError('读取附件期间文件改变')
```

同一修复同步应用到 `voice.read_entries()`（`MAX_AUDIO + 1` → `size + 1`）和 `attachments.read_entries()`。

### 4.2 `chmod(0o600)`：Windows 上 4.9 ms/文件

**现象**

即使读优化后，串行打包仍然要 246 s，与实际 I/O 能力（85 MB/s）不符。

**实测**

对同一批文件分别测三种写法（单位：ms/文件）：

| 操作 | 耗时 |
| --- | --- |
| `open + write` | 2.55 |
| 加 `mkdir(exist_ok=True)` | 5.85 |
| 再加 `chmod(0o600)` | **10.59** |

也就是说，`chmod` 单项 ≈ **4.9 ms**，`mkdir` ≈ **3.3 ms**，两者合计占每文件处理时间的 **78%**。

**根因**

Windows 的 `chmod` 只能切换只读属性，`0o600` 在这里不产生任何实际权限变化，却要走一次完整的文件属性设置流程。而真正的保护来自目录 ACL（`make_private()` 用 `icacls` 设置），与单文件 mode 无关。

**修复**

新增 `runtime.harden(path)`：

```python
def harden(path):
    """Restrict an already written file to its owner where a mode is meaningful."""
    if os.name != 'nt':
        Path(path).chmod(0o600)
    return path
```

Windows 上直接返回，POSIX 上保持原语义。调用点三处：`attachments.collect()`、`voice.collect()`、`attachments.prepare()`。

### 4.3 每文件一次 `mkdir(exist_ok=True)`

**根因**

所有 payload 都落在同一个 `attachments/` 目录，但原实现对每个文件都调一次 `mkdir`。在 Windows 上，`exist_ok=True` 仍然要走完整的创建检查路径，约 3.3 ms/次，15,449 次全部是重复劳动。

**修复**

目录在循环外创建一次：

```python
payload_dir = Path(output) / 'attachments'
payload_dir.mkdir(mode=0o700, exist_ok=True)
```

`voice.collect()` 同样处理。

### 4.4 顺带去掉一次冗余摘要

原流程对一个文件做三次全量遍历：读前摘要、读、读后摘要。读前摘要只把竞态窗口缩短了一个读取时长，却让每个附件多走一遍完整 I/O。

改为**读后一次摘要**，并用 `check_state()` 在打包结束后统一复核全部记录：

```python
h = hashlib.sha256(raw).hexdigest()
if digest(p) != h:            # 只保留这一处校验
    raise ValueError('读取附件期间文件改变')
```

`check_state()` 仍在应用前逐条复核，证据链没有削弱。

---

## 5. 查询放大

### 5.1 `MessageResourceInfo` 没有独立的 `message_svr_id` 索引

**根因**

该表只有复合索引 `MessageResourceInfo_CS_INDEX ON (chat_id, message_svr_id)`。按 `WHERE message_svr_id = ?` 查询无法命中前缀，只能全表扫描。真实数据 41,909 行、15,869 个待查分组，等于 15,869 次全表扫描。

**修复（两处）**

1. `workflow.save_chat()`：按 500 条一批用 `IN` 一次性取出，再在内存里按 `message_svr_id` 分组，保持原有顺序。

```python
for start in range(0, len(wanted), 500):
    batch = wanted[start:start + 500]
    for row in c.execute('SELECT * FROM MessageResourceInfo WHERE message_svr_id IN ('
                         + ','.join('?' for _ in batch) + ') ORDER BY message_id', batch):
        by_server_id.setdefault(row['message_svr_id'], []).append(row)
```

2. `attachments.resource_index()`：为整段会话一次性构建 `server_id → rows` 索引，供媒体定位使用。构建 **0.15 s**。

**验证**

随机抽 60 个分组，逐字段比对"索引结果"与"逐消息查询结果"：**60/60 完全一致**，包含资源类型、大小、md5、chat_id。

### 5.2 每条消息 glob 一次目录

**根因**

`locate()` 对每条消息执行 `folder.glob(token + '*')`，同一目录被重复读取数千次。真实数据 1,165 个媒体目录、58,883 个文件。

**修复**

新增 `directory_listing(root)`，一次性把三类媒体目录（`msg/attach/*/*/Img`、`msg/video/*`、`msg/file/*`）的文件名与大小缓存成 `{folder: [(name, size), ...]}`，`locate()` 改为在内存里按前缀过滤。

**验证**

与 glob 结果逐目录比对：**1,165 个目录、58,883 个文件、0 处差异**；额外开销 8.2 s（一次性）。

> 缓存只影响"定位"，字节仍然来自 `read_file()` 并逐条校验；陈旧缓存最多导致 size 不匹配被报告，不可能把未验证的内容打进包。

---

## 6. 并发改造

### 6.1 为什么线程有效

Python 有 GIL，但这次工作负载的关键操作都会释放 GIL：

- 文件 `read` / `write`（CPython 在阻塞 I/O 期间释放）；
- `hashlib` 摘要（大 buffer 时释放）；
- AES 运算通过 ctypes 进入 Windows CNG 或 SQLCipher 的 C 实现，完全在 GIL 之外。

因此 `ThreadPoolExecutor` 能拿到真实的并行度。

### 6.2 三个必须保住的约束

1. **payload 命名是顺序的**（`attachments/000001.bin`），所以写入必须串行；
2. **`plan_hash = digest(sync-plan.json)` 必须稳定**，所以结果必须按输入顺序返回；
3. **内存不能随数据量增长**，所以不能先把全部 payload 攒在内存里再写。

### 6.3 实现

- 把原来的"定位 + 解码"两阶段融合成单个 `media_job()`，逐条返回 `(entry, stage, files, decoded, error)`；
- 用 `pool.map`（保序）以 128 条为一个 chunk 分批返回；
- 主线程按返回顺序串行写 payload、累计总量、记录清单；
- `worker_count() = max(1, min(8, cpu_count))`；
- `check_state()` 在条目数 ≥ 512 时并行复核哈希。

`stage` 字段区分错误来源（`locate` / `decode` / `missing` / `unsupported`），因为"本地文件无法验证"和"容器格式不支持"的处置方式不同。

### 6.4 效果

| | 串行 | 8 线程 |
| --- | --- | --- |
| 打包耗时 | 246.0 s | **116.9 s（2.1×）** |
| 条目数 | 11,235 | 11,235 |
| payload 数 | 15,449 | 15,449 |
| `manifest.json` SHA-256 | `b6fa84b7…` | `b6fa84b7…`（相同） |
| payload 逐文件 SHA-256 | — | 全部相同 |

2.1× 而不是接近 8×，原因是写入仍然是串行的（受命名与顺序约束），并行只覆盖读取、校验和解码。

---

## 7. 验证方法

本报告的每一条结论都有可复现的验证路径：

1. **等价性**：串行与线程各跑一次，比较 `manifest.json` 的 sha256 与每个 payload 的 sha256。相等即字节等价。
2. **查询等价**：抽样 60 个 `server_id` 分组，比对索引与逐条查询的全部字段。
3. **目录等价**：比较 `directory_listing()` 与 `glob` 在同一批目录上的结果集合。
4. **回归测试**：`python -m unittest discover -s tests -p "test_*.py" -t tests`，本次改动相关 98 项通过（含 33 项因缺少真实库跳过）。
5. **端到端**：真实数据完整跑完一次 `make_replace_plan`，核对预览计数与磁盘实际文件数。

端到端结果：

```
PLAN OK in 1518.4s
added=420716  removed=420728
voice_added=8192   voice_skipped=0    voice_blocked=0
image_added=8998   image_key_unavailable=1149
                   image_source_unavailable=630
                   image_source_state_unsupported=4309
video_added=148    video_source_unavailable=26   video_unsupported=6
file_added=112     file_source_unavailable=59
attachments_skipped=6388   attachment_state_skipped=4518
```

剩余的 1518 s 主要花在 `prepare()`——目标侧对 18,495 个候选文件做重加密，目前仍是串行，本轮**故意未改动**（见第 9 节）。

---

## 8. 媒体跳过的归因

6,088 张图片被跳过，用真实 `media_job` 重放逐条归因，与计划计数完全吻合：

| 原因 | 张数 | 本质 | 可否挽回 |
| --- | --- | --- | --- |
| `image_source_state_unsupported` | 4,309 | 消息状态不在 `status=3 & upload_status=0` 白名单内 | 实测其中 3,492 张可正常解密 |
| `image_key_unavailable` | 1,149 | 主图解出 `wxgf` 容器（微信 HEIF 变体），无转换能力 | 缩略图可救，原图需转换器 |
| `image_source_unavailable` | 630 | 本地只有 `_t.dat` 缩略图，原图从未下载 | 不可挽回 |

状态分布进一步说明问题不是"图片坏了"：

| status | 张数 | 收发方向 | 本地有原图 |
| --- | --- | --- | --- |
| 2 | 1,906 | 全部为自己发出 | 100% |
| 4 | 1,091 | 全部为对方发来 | 83% |
| 0 | 1,312 | 双方 | 100% |

方向与状态严格对应，说明这几种状态是**投递/落地阶段标记**，不是损坏标记。当前实现只接受 `status=3`，属于过度保守。

---

## 9. 已知限制与未完成项

1. **`prepare()` 仍为串行**：目标侧重加密 18,495 个文件是当前最大的单点耗时（约 1500 s）。可并行的部分与 `collect()` 类似，但涉及事务边界与命名顺序，需单独设计。
2. **`wxgf` / HEIF 无转换能力**：1,149 张主图只能整条跳过。当前 `media_job()` 在任一文件失败时放弃整条消息，未做逐文件降级——缩略图其实可用。
3. **状态白名单过窄**：`status ∈ {0, 2, 4}` 的 4,309 张尚未纳入。放宽前需要确认这些状态在客户端显示与方向语义上无副作用。
4. **Windows 上 `harden()` 为空操作**：安全性完全依赖目录 ACL。若用户把 bundle 放到非私有目录，文件权限不受本工具控制。
5. **线程数固定上限 8**：未按磁盘队列深度自适应。在更快的介质上可能不是最优。

---

## 10. 改动清单

| 文件 | 变更 | 关键点 |
| --- | --- | --- |
| `chat_rescue/attachments.py` | +322 / −89 | `read_file` 定长读取、`directory_listing`、`media_job`、`collect` 流式并发、`MAX_TOTAL` 8 GiB、`xml_file` 拆分超限语义 |
| `chat_rescue/voice.py` | +22 / −7 | `WINDOWS_VOICE_STATUS`、`extended` 状态白名单、目录外提、定长读取、`harden` |
| `chat_rescue/media.py` | +30 / −3 | `voice_table_guard()` 形状级校验 |
| `chat_rescue/workflow.py` | +45 / −4 | `PackedIdentityConflict`、缺失 `server_id` 计数、`MessageResourceInfo` 批量查询 |
| `chat_rescue/replacement.py` | +5 / −5 | 复用 `voice_table_guard`、传递 `excluded_identity_conflicts` |
| `chat_rescue/runtime.py` | +15 / −0 | `harden()` |

---

## 附录：复现环境变量

```bash
export SQLCIPHER_LIBRARY=D:/ChatRescue/runtime/e_sqlcipher.dll
python -m unittest discover -s tests -p "test_attachments.py" -t tests
```

线程数、chunk 大小、容量上限均在 `attachments.py` 顶部，集中可调。
