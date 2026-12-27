# 命令说明

0.5.6 同时提供默认关闭的 Windows 媒体本体实验开关：原语音及图片/视频/文件可独立启用，语音须补齐媒体库密钥，附件须本地文件和可验证目标证据。媒体仅有合成离线与加密应用/撤回验证，真实 Windows 结构、打开/播放与手机迁移未验收；缺证据停止。详见 [Windows 媒体实验](windows-media.md)。

0.5.6 修复原生辅助表兼容误报：只对已观察的 MessageGroupTimeInfo 可选布局、未读列表与 biz_info 的字段顺序差异按明确结构核验；会话主表与未知结构检查保留。A 的数据与物理字段顺序保持，分片分配规则沿用 0.5.5。见 [0.5.6 说明](releases/v0.5.6.md)。

0.5.5 新增 A/B 必需结构与候选索引核对；通过未改动会话的独立原生范围证据识别分片，按时间分配源消息，证据不足即停止。仅在候选中清理所选会话失效的搜索范围，预览显示每片数量与日期；真实微信显示、搜索重建与手机迁移仍需本人验收。见 [0.5.5 说明](releases/v0.5.5.md)。

0.5.4 修正当前 Windows 单聊的 packed 字段含义：字段 1 为发送者、字段 2 为接收者，均按各消息分片的 Name2Id 校验并映射到目标分片，不能当固定 3/2 方向值。4.2.0.13 回执导出使用独立 participant-ids 配置；本版 B→A 模式可复用已验证的旧 Windows 回执，逐条执行发送/接收双方身份检查，不改旧报告或伪造版本。已有的 0.5.3 失败任务保留，重新生成预览。真实证据为所提供账号对的文本元数据配对，不能外推客户端、手机或所有非文本已验收。

0.5.3 Windows 桌面版只生成 **B → A 单会话替换**：B 是唯一聊天来源，A 原会话在候选副本中移除后重建，其他会话和 A 草稿保留，B 不写入。系统类型 10000、10002 暂不导入并按类型计数；不把其他未知方向或发送者错误当作中立条目忽略。未知普通方向显示实际值、预期值和类型并停止。替换会移除 A 独有的此会话消息，必须先核对具体移除/导入数量与原件，再确认应用；不要人工删除真实聊天。CLI 原有双向模式保留，不能将其说明当作本版桌面默认行为。

本地开发版0.5.0提供可选Mac原语音和图片、视频、文件附件实验模式，新增文件规则见[附件实验说明](attachment-recovery.md)和[语音说明](voice-recovery.md)。已发布0.3.7下载包不包含这些改动；实际打开/播放和手机迁移尚未验收。下面未注明媒体的步骤仍指基础模式。

Mac 本地开发版的取钥、`verify-keys`、`export-db` 和桌面聊天统计现覆盖全部 `message_N.db` 消息分片，必要库数量随分片增加；取钥回执保存每个账号的必要库清单。恢复 bundle 和恢复写入仍限单分片，多分片读取通过后会明确停止生成恢复预览。详见[分片检查记录](message-shards-progress.md)。Windows 不随本次修改扩大支持范围。

所有命令在仓库根目录执行，无需 pip 安装：

```sh
python3.14 -m chat_rescue --help
python3.14 -m chat_rescue doctor
```

完整的 A/B 操作顺序见 [恢复 SOP](recovery-sop.md)。命令不会自动完成登录、身份确认或手机迁移。

| 命令 | 用途 | 微信状态 |
| --- | --- | --- |
| `roots` | 列出本机 `db_storage` 目录，仍需核对所属账号 | 建议退出后选目录 |
| `contacts` | 按查询词列出明文 contact 库的 username/nick_name/remark | 输入为明文副本 |
| `doctor` | 检查环境，提供处理建议，不读取聊天正文 | 无需为环境检查登录 |
| `prepare-key-app` | 复制并重签专用微信副本，拒绝覆盖 | 所有微信进程退出 |
| `capture-keys` | 用固定上游捕获代码启动专用副本，保存经过匹配验证的密钥 | 先退出原版，再按提示登录副本 |
| `export-db` | 复制 DB/WAL/SHM，解密副本并报告 | 所有微信进程退出 |
| `save-chat` | 从明文库导出指定双方的单聊 bundle | 输入为明文副本 |
| `plan-restore` | 备份全部目标分片及辅助库，生成候选与恢复预览 | 所有微信进程退出 |
| `apply` | 校验并应用已检查的计划，保留原件 | 所有微信进程退出 |

## 取钥

```sh
python3.14 -m chat_rescue prepare-key-app \
  --app '/Applications/微信.app' --output "$WORK/WeChat-debug.app"
python3.14 -m chat_rescue capture-keys \
  --app "$WORK/WeChat-debug.app" --db-root "$SOURCE_DB" \
  --output "$WORK/source-keys.json" \
  --original-app '/Applications/微信.app'
```

`--original-app` 用于核对原版签名未改变；取钥结束不自动重启原版，需要时手动正常打开。保留专用副本的固定位置以保留已授予的权限。`capture-keys` 使用 Apple `/usr/bin/python3` 和 LLDB；项目其他命令使用 Python 3.14。不要用 Homebrew Python 替换取钥内部使用的系统 Python。保存的密钥必须匹配指定数据库的盐值并通过 HMAC 检查；账号身份仍需人工确认。

## 导出与会话保存

```sh
python3.14 -m chat_rescue export-db \
  --db-root "$SOURCE_DB" --keys "$WORK/source-keys.json" \
  --output "$WORK/source-plain"
python3.14 -m chat_rescue save-chat \
  --plain-root "$WORK/source-plain" --owner "$OWNER_B" --peer "$PEER_A" \
  --output "$WORK/chat"
```

导出保留 `Name2Id` 等表的隐式 rowid，不修改原库。Mac 和 Windows 导出全部编号消息分片，以及 `message/message_resource.db`、`session/session.db`、`contact/contact.db`。语音模式另需媒体库：当前 Windows 源码枚举全部已有规范编号 `media_N.db`，Mac/legacy 仍限 `media_0.db`；所有必要库逐片核验，不能只检查第零片。输出沿用原相对路径，`_encrypted_snapshot/` 保留加密原件和存在的 WAL/SHM，`export-report.json` 绑定账号父目录、完整消息分片清单及逐文件哈希。Mac/legacy 媒体的 `save-chat` 仍拒绝多消息分片；Windows 媒体 bundle 支持多消息片，恢复使用可验证分片的 `plan-replace`。各模式均校验报告绑定，不接受任意拼装或改写的明文库。`--owner` 是源库所属账号 B 的内部 wxid，`--peer` 是 A 的内部 wxid。仅支持指定双方的单聊 bundle，不把整库当作分享产物。

bundle 包含原始消息字段、BLOB 的 base64 表示、参与者映射、会话摘要和资源元数据，不包含密钥。base64 是编码，不是加密。消息中的文件卡片、名片或资源路径不能证明附件内容完整，工具不自动下载附件。

## 目录与身份查询

```sh
python3.14 -m chat_rescue roots
python3.14 -m chat_rescue contacts --plain-root "$WORK/source-plain" \
  --query '替换为联系人昵称、备注或内部wxid'
```

`contacts` 输出 `username`、`nick_name`、`remark`。命令参数使用精确的 `username`，不能使用昵称或备注替代。账号 `db_storage` 父目录必须等于 owner，或以 owner 加 `_` 开头；同名联系人仍需本人核对。

按编号数字顺序识别全部现有消息分片，允许编号不连续。单聊可以跨分片，每个分片使用自身的 `Name2Id` 解释发送者；相同真实编号的等价源消息合并，冲突拒绝。目标去重/碰撞检查覆盖所有分片及其他会话。新增消息写入已包含该会话的最大编号分片；该会话不存在时写入现有最大编号分片，不自动创建新分片。新本地消息编号避开同会话其他分片已有编号，资源和会话引用使用实际消息编号。报告新增 `source_message_shards`、`target_message_shards`、`target_message_shard`。Mac/旧 `legacy-v1` 仍限类型 1、42 与 49 子类型 6。

Windows 4.2.0.12 的真实方向证据仍限文本。源码新增 `windows-4.2.0.12-structured`：对所有正 int64 消息类型（含 49 的子类型）按明确的 packed 发送者/方向结构转换，保留原始类型、正文及其他字段，并重建资源与会话索引。方向缺失/冲突、无真实正 server_id 或结构不兼容仍整段拒绝。所有类型的结构转换已有合成验证，非文本客户端显示与附件本体未验证。旧 `windows-4.2.0.12-text` bundle 仍限文本。匹配的 Windows 取钥回执使 `export-report.json` 和 bundle 携带 `direction_profile`，恢复分别按源、目标配置转换；候选明文的 `direction-profile.json` 保留目标配置，供再次验证使用。缺失配置的旧 bundle 按 `legacy-v1` 处理，未知配置拒绝。Windows 文本的一秒本地时间差去重条件和 `timestamp_variants_preserved` 见 [Windows 说明](windows.md)；不会覆盖已有消息的本地时间。

## 预览与应用

```sh
python3.14 -m chat_rescue plan-restore \
  --source "$WORK/chat" --target-db-root "$TARGET_DB" \
  --target-keys "$WORK/target-keys.json" --target-owner "$OWNER_A" \
  --output "$WORK/restore-plan"
python3.14 -m chat_rescue apply --plan "$WORK/restore-plan"
```

`plan-restore` 的目标是 A 的实际数据库根目录与 A 的密钥。它保留真实 `server_id`，翻转本地视角字段，同编号同消息去重，对编号碰撞与不支持类型拒绝自动覆盖或恢复。此阶段校验明文完整性和加密候选，只生成候选，不写入 live 数据库。输出 `target-plain/`（含快照）、`recovered-plain/`、`candidates/`、`preview.json` 和 `plan.json`。`preview.json` 仅含数量与映射，逐条内容需在本机查看 `recovered-plain`，可执行步骤见 SOP。

`apply` 会比对计划记录的原库（含 WAL/SHM）和候选哈希；身份、明文完整性与加密验证在计划阶段完成，应用不再次解密验证。原库变化、计划重复应用或验证失败时不能继续。不要编辑计划或候选文件来绕过检查。应用的 `originals/` 保存全部消息分片、资源/会话库和 contact 原件及存在的 WAL/SHM。新增/删除分片或孤立 sidecar 也会拒绝应用。`applied.json` 为成功回执，`rollback.json` 为回撤回执；`apply-started.json` 表示已尝试或中断，不能重复应用。部分失败尝试回撤；回撤成功与否必须查看实际报告，不能因命令退出就推断成功。

## 输出与隐私

以每次命令给出的报告路径和状态为准。不要把密钥、明文数据库、bundle、候选或原件的完整内容贴到公开问题单。若要反馈错误，提供经过脱敏的命令名、环境版本、错误类别与最小复现步骤；不要提供真实路径、账号标识或聊天正文。

## Windows 与新增离线命令

0.6.1 的 inspect-windows-app 不再按版本前缀拦截官方 x64 程序。离线回执验证完整四段文件版本，不限定发行系列。实时取钥仍限 4.2.x.x。

0.6.1 Windows 单聊替换的协调清单在 directions.A 中增加 excluded_missing_server_id 和 plan_sha256。只有此模式下，来源身份与方向通过核对、编号为空或 0 的条目才排除。数量大于 0 时声明 windows-replacement-excluded-local-v1，预览与本人确认均须显示数量。应用前核对 A 子计划摘要及排除数量。普通 save-chat、旧双向模式及 Mac 不采用这一排除规则。媒体能力见[媒体说明](windows-media.md)。

Windows 运行方式为 `py -3.14 -m chat_rescue`，完整前置条件、PowerShell 示例和支持边界见 [Windows 说明](windows.md)。原有 Mac 参数保留；Windows 不能执行 Mac 的 prepare-key-app/capture-keys。

- `init-work --output <新目录>`：创建私有工作目录；Windows 设置并验证 ACL。
- `roots [--search-path <xwechat_files或db_storage>]`：允许重复指定自定义数据位置；Windows 默认搜索系统 Documents。
- `verify-keys --db-root <目录> --keys <私有JSON>`：微信退出后，只读核对全部消息分片及三个辅助库的密钥与完整性，不输出密钥；不替代身份与结构验证。
- `plan-sync --a-root <目录> --a-keys <JSON> --a-owner <username> --b-root <目录> --b-keys <JSON> --b-owner <username> --output <新目录>`：生成双方本机补齐预览，不改原库。
- `apply-sync --plan <目录>`：用户确认具体双向计划后协调应用，核对 sync-result.json 与各侧回执。
- `undo-sync --plan <目录>`：仅撤回完整应用且双方库没有后续变化的双向任务；不是单向 rollback 子命令。

Windows `doctor.ready` 仅表示离线运行依赖就绪；`key_capture_available=false`，不要求 Apple LLDB。

Windows 4.2.0.x x64 新增实验命令：`inspect-windows-app --exe <原版程序>` 检查完整版本、PE 架构、腾讯签名与哈希；`capture-windows-keys --pid <明确PID> --exe <原版程序> --db-root <本次账号目录> --owner <本人确认username> --output <私有新JSON> [--timeout 120]` 只读扫描当前用户指定进程。此命令执行时需要原版微信已由本人登录运行；不使用 Mac 的副本命令。所选账号全部消息分片及三个辅助库的 HMAC 与完整性全部通过才保存；回执 `verified_databases` 列出精确路径、`verified_required_databases` 为实际库数（分片数 + 3），随后由本人正常退出微信，再 verify-keys / export-db。`experimental_windows_capture_available` 表示命令可尝试，真实取钥与客户端兼容性仍未验收，详见 Windows 说明。
