"""Check the selected file using the system Authenticode provider, without running it."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess


# Avoid module auto-discovery, console encoding changes and JSON conversion.
# Only fixed ASCII status tokens cross the process boundary, never the subject.
_VERIFY = r"""
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
$env:PSModulePath = $PSHOME + '\Modules'
try {
    Import-Module -Name ($PSHOME + '\Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1')
} catch { exit 21 }
try {
    $s = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $env:CHAT_RESCUE_INSPECT_EXE
    $tencent = [bool]($s.SignerCertificate.Subject -match 'Tencent|\u817e\u8baf')
    [string]$s.Status + ' ' + [string]$tencent
} catch { exit 22 }
"""


def _system_powershell():
    system = ctypes.WinDLL('kernel32', use_last_error=True).GetSystemDirectoryW
    system.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    system.restype = wintypes.UINT
    buf = ctypes.create_unicode_buffer(32768)
    if not 0 < system(buf, len(buf)) < len(buf):
        raise OSError('System directory unavailable')
    return Path(buf.value) / 'WindowsPowerShell/v1.0/powershell.exe'


def require_tencent_signature(executable):
    try:
        shell = _system_powershell()
        result = subprocess.run(
            [str(shell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', _VERIFY],
            cwd=shell.parent, env=dict(os.environ, CHAT_RESCUE_INSPECT_EXE=str(executable)),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=45)
    except subprocess.TimeoutExpired:
        raise RuntimeError('签名检查超时。请检查系统时间与网络连接，再点“检查并开始”。') from None
    except OSError:
        raise RuntimeError('无法启动系统 Windows PowerShell。请检查系统组件和运行权限后再试。') from None
    if result.returncode == 21:
        raise RuntimeError('无法加载系统内置 Microsoft.PowerShell.Security 模块。请检查 Windows PowerShell '
                           '组件是否完整，受管理电脑请联系管理员。')
    if result.returncode == 22:
        raise RuntimeError('系统未能读取程序签名。请确认所选微信主程序仍在本机且可读取，再重新检查。')
    fields = result.stdout.split()
    if result.returncode or len(fields) != 2 or fields[1] not in (b'True', b'False'):
        raise RuntimeError('Windows PowerShell 未返回有效签名检查结果。请检查系统组件和运行权限。')
    status, tencent = fields
    if status != b'Valid':
        reason = {b'NotSigned': '文件未签名', b'HashMismatch': '文件内容与签名不符',
                  b'NotTrusted': '系统不信任签名证书'}.get(status, '系统未能确认签名有效')
        raise ValueError(f'微信程序签名检查未通过（{reason}）。请重新选择腾讯官方微信主程序。')
    if tencent != b'True':
        raise ValueError('签名发布者与腾讯不符。请选择腾讯官方微信的 Weixin.exe 或 WeChat.exe。')
