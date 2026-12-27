"""Installer diagnostics. No WeChat installation or running client is used."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from chat_rescue import windows_capture, windows_signature as signature


class SignatureTests(unittest.TestCase):
    def setUp(self):
        self.shell = Path.cwd() / 'system' / 'powershell.exe'
        self.selected = Path.cwd() / "目录 [1] '中文'" / 'Weixin.exe'
        self.enterContext(patch.object(signature, '_system_powershell', return_value=self.shell))
        self.enterContext(patch.object(subprocess, 'CREATE_NO_WINDOW', 0, create=True))
        self.run_process = self.enterContext(patch.object(subprocess, 'run'))

    def test_valid_tencent_requires_system_verifier_and_literal_file_argument(self):
        self.run_process.return_value = subprocess.CompletedProcess([], 0, b'Valid True\r\n')
        signature.require_tencent_signature(self.selected)
        args, kwargs = self.run_process.call_args
        command = args[0]
        self.assertEqual(command[0], str(self.shell))
        self.assertIn('-NoProfile', command)
        self.assertIn('-NonInteractive', command)
        self.assertIn("PSModuleAutoLoadingPreference = 'None'", command[-1])
        self.assertIn(r'\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1', command[-1])
        self.assertIn('Get-AuthenticodeSignature -LiteralPath $env:CHAT_RESCUE_INSPECT_EXE', command[-1])
        self.assertNotIn(str(self.selected), command[-1])
        self.assertEqual(kwargs['env']['CHAT_RESCUE_INSPECT_EXE'], str(self.selected))
        self.assertEqual(kwargs['cwd'], self.shell.parent)
        self.assertGreater(kwargs['timeout'], 0)

    def test_invalid_signatures_and_other_publishers_never_pass(self):
        for output, expected in [(b'NotSigned False', '未签名'), (b'NotTrusted True', '不信任'),
                                 (b'HashMismatch True', '内容与签名不符'), (b'UnknownError True', '未通过'),
                                 (b'Valid False', '发布者')]:
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, expected):
                self.run_process.return_value = subprocess.CompletedProcess([], 0, output)
                signature.require_tencent_signature(self.selected)

    def test_unavailable_verifier_and_invalid_responses_are_distinct_from_invalid_signature(self):
        for code, output, expected in [
            (21, b'', 'Security'), (22, b'', '读取程序签名'), (1, b'Valid True', '未返回'),
            (0, b'Valid True\nValid False', '未返回'), (0, b'\xff', '未返回'),
        ]:
            with self.subTest(code=code, output=output), self.assertRaisesRegex(RuntimeError, expected):
                self.run_process.return_value = subprocess.CompletedProcess([], code, output)
                signature.require_tencent_signature(self.selected)
        for error, expected in [(FileNotFoundError(), '启动系统'), (subprocess.TimeoutExpired([], 45), '超时')]:
            with self.subTest(error=error), self.assertRaisesRegex(RuntimeError, expected):
                self.run_process.side_effect = error
                signature.require_tencent_signature(self.selected)


@unittest.skipUnless(os.name == 'nt', 'Windows file verification')
class SystemSignatureTests(unittest.TestCase):
    def test_system_binary_is_signed_but_not_tencent_even_without_path_or_user_modules(self):
        with patch.dict(os.environ, {'PATH': '', 'PSModulePath': ''}):
            shell = signature._system_powershell()
            self.assertTrue(shell.is_absolute())
            with self.assertRaisesRegex(ValueError, '发布者'):
                signature.require_tencent_signature(shell)

    def test_offline_inspection_has_no_version_range_but_requires_valid_signature(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(windows_capture, 'require_tencent_signature') as verify:
            test_binary = Path(tmp) / 'Weixin.exe'
            shutil.copyfile(sys.executable, test_binary)
            info = windows_capture.inspect_installation(test_binary)
            self.assertFalse(info['file_version'].startswith('4.2.'))
            verify.assert_called_once_with(test_binary.resolve())
            verify.side_effect = ValueError('签名无效')
            with self.assertRaisesRegex(ValueError, '签名无效'):
                windows_capture.inspect_installation(test_binary)
