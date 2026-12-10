"""Offline tests for the macOS port helpers (run on any platform)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault('APPDATA', tempfile.mkdtemp(prefix='vd-macos-test-'))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app_update, platform_util, proc_job, runtime_update, secure_store  # noqa: E402


class PlatformUtilTest(unittest.TestCase):
    def test_exe_name(self):
        with mock.patch.object(platform_util, 'IS_WINDOWS', True):
            self.assertEqual(platform_util.exe_name('ffmpeg'), 'ffmpeg.exe')
        with mock.patch.object(platform_util, 'IS_WINDOWS', False):
            self.assertEqual(platform_util.exe_name('ffmpeg'), 'ffmpeg')

    def test_data_base_macos(self):
        with mock.patch.object(platform_util, 'IS_WINDOWS', False), \
                mock.patch.object(platform_util, 'IS_MACOS', True):
            self.assertTrue(platform_util.data_base().endswith('Library/Application Support'))

    def test_trash_path_macos_moves_to_trash(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as work:
            target = os.path.join(work, 'gone.txt')
            with open(target, 'w', encoding='utf-8') as f:
                f.write('x')
            with mock.patch.object(platform_util, 'IS_MACOS', True), \
                    mock.patch.dict(os.environ, {'HOME': home}):
                self.assertTrue(platform_util.trash_path(target))
            self.assertFalse(os.path.exists(target))
            self.assertTrue(os.path.isfile(os.path.join(home, '.Trash', 'gone.txt')))


class SecureStoreMacTest(unittest.TestCase):
    def test_aes_gcm_roundtrip_with_mocked_keychain(self):
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest('cryptography not installed')
        with mock.patch.object(secure_store, '_keychain_key', return_value=b'k' * 32):
            blob = secure_store._mac_protect(b'secret-cookie')
            self.assertNotIn(b'secret-cookie', blob)
            self.assertEqual(secure_store._mac_unprotect(blob), b'secret-cookie')
            with self.assertRaises(OSError):
                secure_store._mac_unprotect(blob[:-1] + b'x')


class RuntimeUpdateTest(unittest.TestCase):
    def test_deno_asset_names(self):
        with mock.patch.object(runtime_update.sys, 'platform', 'darwin'), \
                mock.patch.object(runtime_update.platform, 'machine', return_value='arm64'):
            self.assertEqual(runtime_update._asset_name(), 'deno-aarch64-apple-darwin.zip')
            self.assertTrue(runtime_update.supported())


class AppUpdateMacTest(unittest.TestCase):
    def test_macos_asset_selected(self):
        data = {'html_url': 'https://example.invalid/r', 'published_at': '2026-11-10T08:00:00Z',
                'body': '## 更新内容\n### 新功能\n- [macOS] 新增 Mac 版\n- [安卓版] 手机功能',
                'assets': [
                    {'name': 'LinkDownloader-9.9.9-windows-setup.exe', 'size': 1,
                     'browser_download_url': 'https://example.invalid/win', 'digest': 'sha256:' + 'ab' * 32},
                    {'name': 'LinkDownloader-9.9.9-macos-arm64.zip', 'size': 2,
                     'browser_download_url': 'https://example.invalid/mac.zip', 'digest': 'sha256:' + 'cd' * 32},
                    {'name': 'LinkDownloader-9.9.9-macos-arm64.dmg', 'size': 3,
                     'browser_download_url': 'https://example.invalid/mac.dmg', 'digest': 'sha256:' + 'ef' * 32},
                ]}
        rel = app_update.parse_release(data, 'macos', '2.7.0')
        self.assertEqual(rel['name'], 'LinkDownloader-9.9.9-macos-arm64.dmg')
        self.assertIn('新增 Mac 版', str(rel['sections']))
        self.assertNotIn('手机功能', str(rel['sections']))


class ProcJobPosixTest(unittest.TestCase):
    def test_creationflags_stripped_on_posix(self):
        if os.name == 'nt':
            self.skipTest('POSIX only')
        self.assertTrue(proc_job.install())
        import subprocess
        out = subprocess.run([sys.executable, '-c', 'print(42)'], capture_output=True,
                             text=True, creationflags=12345)
        self.assertEqual(out.stdout.strip(), '42')


if __name__ == '__main__':
    unittest.main(verbosity=2)
