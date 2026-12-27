# Windows 安装包与跨电脑部署

**Windows 0.6.1 x64 实验版**可选择安装版或便携版。两者使用本机腾讯官方微信，均不附带微信，也不要求卸载或重装微信。[下载 0.6.1](https://github.com/Bccccccs/chat_rescue/releases/tag/v0.6.1) · [三步操作教程](windows-beginner-guide.md) · [完整版本对照](releases/README.md)

## 新电脑使用

1. 确认系统为 Windows 10 build 19041+ 或 Windows 11 x64，具备 .NET Framework 4.8+。准备本机腾讯官方微信 x64。其他 Windows 版本、ARM64 和干净虚拟机的完整兼容性尚未验收。
2. 从项目发布页下载下表中的一项，可用同页的 [SHA256SUMS.txt](https://github.com/Bccccccs/chat_rescue/releases/download/v0.6.1/SHA256SUMS.txt) 核对文件。
3. 打开 Chat Rescue，点 **“检查并开始”**。如果没有自动找到微信，点“选择微信程序”选择官方 `Weixin.exe` 或 `WeChat.exe`。通过检查后，可在页面底部展开“查看程序和备份位置”。签名检查超时可核对系统时间和网络，系统 PowerShell 组件不可用时请联系管理员。
4. 操作按 **选择两个账号 → 核对聊天记录 → 确认恢复** 进行。先得到双方授权并备份。需要媒体时，在授权卡片的“同时恢复”一行勾选。提供方 B 的聊天需在 B 自己的电脑微信完整可见。两边可按任意顺序核验。找不到账号时点“选择微信文件夹”，选择 `xwechat_files` 或直接包含它的目录，再核对列表。
5. 保持微信退出，点“生成恢复预览”。**恢复时会用 B 的记录重建误删方 A 的整段单聊，A 独有的消息可能被移除。** 其他聊天和 A 草稿保留，B 只读。核对预览后点“已核对，下一步确认恢复 →”，再点“确认恢复这段聊天”。确认弹窗中的具体计划后才会写入。电脑显示、媒体和手机迁移需要分别验收。

**微信版本要求因读取方式而异。** 程序检查、使用已有授权资料离线重新核验和恢复都不要求版本号以 4.2 开头。请保留密钥与配套回执，回执须有完整四段版本号。微信须通过官方签名与 x64 架构检查，账号和数据库须重新核验。未逐一实机验收其他版本。若需登录微信实时读取账号，仍限微信 4.2.x.x x64，一次登录一个账号。

| 下载 | 安装方式 |
| --- | --- |
| [Chat-Rescue-0.6.1-Windows-x64-Setup.exe](https://github.com/Bccccccs/chat_rescue/releases/download/v0.6.1/Chat-Rescue-0.6.1-Windows-x64-Setup.exe) | 双击安装到当前用户的 `%LOCALAPPDATA%\Programs\ChatRescue`，提供开始菜单和可选桌面快捷方式。 |
| [Chat-Rescue-0.6.1-Windows-x64-Portable.zip](https://github.com/Bccccccs/chat_rescue/releases/download/v0.6.1/Chat-Rescue-0.6.1-Windows-x64-Portable.zip) | 点“全部解压”，运行文件夹里的 `ChatRescue.exe`。请保留同目录的 `runtime`、`app`、`backend-config.json`、文档和许可文件。 |

Chat Rescue 安装程序尚未进行项目代码签名，Windows 可能显示未知发布者或阻止运行。请核对来源和校验文件，无法确认时停止安装，不要关闭系统安全功能。工具在启动恢复流程前还会单独核对腾讯微信程序的签名。

## 自动配置的边界

| 项目 | 处理方式 |
| --- | --- |
| Python、SQLCipher 和时区数据 | 使用包内的 Python 3.14.10、SQLCipher 4.5.2 community DLL 和 tzdata 2025.2，无需单独下载安装，不修改全局 PATH。 |
| .NET Framework 4.8+ | 使用系统运行时。安装器发现缺失时提示安装或修复并停止，不静默提权。 |
| 微信与账号 | 由本人安装、登录、授权和确认。微信登录与同步仍需满足微信自身的网络要求。 |
| 图片、视频、文件与语音 | 媒体选项默认关闭。在第一步选择后，程序只处理可核对的本地媒体，逐项统计跳过原因。更改语音选项需重新读取双方。 |
| 升级与卸载 | 程序和用户资料分开保存。卸载程序会保留私有任务、密钥、备份和微信记录。 |

默认工作区为 `%LOCALAPPDATA%\ChatRescue\Desktop`，可点 **“打开备份与任务文件夹”** 查看。工作区有私有访问权限，可能含密钥、聊天和整库原件，绝不能作为安装包交给他人。

## 换电脑继续任务

仅复制程序不能转移聊天和任务。同一位授权操作者可在旧电脑点 **“导出任务到另一台电脑”**，私密复制生成的整个目录。在新电脑点 **“从另一台电脑导入任务”**，选择包含 `transfer.json` 的目录。软件会核对清单和哈希。

新电脑仍需准备双方实际微信数据，重新选择目录、核验账号并生成新预览。旧预览和应用或中断回执仅供查看，无法跨电脑直接应用或撤回。已应用或中断时先保留原件、核查回执，不重复应用。详细操作见[换电脑继续任务](windows-beginner-guide.md#换电脑继续任务)。

不同参与者之间只交付双方授权、核验过的单聊 bundle，不传递整个工作区、换机任务、账号目录或密钥。操作见 [Windows CLI](windows.md)。

## 从旧版升级到 0.6.1

等待当前操作完成，关闭 Chat Rescue 后安装新版。便携版请完整解压到新目录，避免混用新旧文件。打开后检查左下角是否显示 0.6.1。保留旧任务、密钥、原件和报告。对未应用的任务重新核验并生成新预览，特别留意缺少消息编号而不导入的数量，以及媒体文件跳过原因。

如果原任务有应用或中断历史，先核查结果。只有开始回执或应用结果不明确时，保持微信退出，按[失败处理](troubleshooting.md)操作。不要修改回执或重新应用。

## 维护者构建

在 Windows x64 构建机准备 Python 3.14 与 Inno Setup 6.7.4。固定源码提交后，在仓库根目录执行以下命令。

```powershell
py -3.14 desktop/windows/package.py --iscc 'C:\你的InnoSetup目录\ISCC.exe' --output 'dist\windows-release-0.6.1'
```

构建器从固定来源获取依赖，核对源码内的 SHA256，也接受 `--python-archive`、`--cipher-archive` 使用同哈希缓存。Inno Setup 从[官方页面](https://jrsoftware.org/isdl.php)取得并验证签名，仅用作构建工具。请用尚不存在的新目录作为 `--output`。保留失败现场，`--allow-dirty` 仅供本地试验。公开发布使用已提交的干净源码。

产物包括安装 EXE、便携 ZIP、`SHA256SUMS.txt`，以及包含文件清单与源码提交标识的 `portable/release-manifest.json`。只打包 Git 索引内允许的源码、文档和许可，排除缓存、数据库、密钥及私人截图。包内 Python 使用独立的 `._pth` 和相对路径，不依赖开发者源码目录或全局 PYTHONPATH。

构建依赖及分发说明见 [Python 嵌入式发行](https://docs.python.org/3.14/using/windows.html#the-embeddable-package)、[Microsoft .NET Framework](https://learn.microsoft.com/en-us/dotnet/framework/install/on-windows-and-server) 和 [SQLCipher 许可](https://www.zetetic.net/sqlcipher/license/)。包内附相关许可和声明。

## 当前验证

维护时在隔离目录检查包内运行时、空白设置和文件清单。安装、卸载与用户资料保留等各版验证结果以[测试记录](testing.md)为准。仅凭版本检查、合成数据和本机打包结果，无法证明其他电脑上的真实微信显示、媒体播放或手机迁移效果。
