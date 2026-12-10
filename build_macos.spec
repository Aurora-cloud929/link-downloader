# PyInstaller configuration for the Apple Silicon macOS .app bundle.
# Build with ./build_macos.sh (it prepares pan-engine, ffmpeg and the icon).
import json
import os
from importlib import metadata as _md

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hiddenimports = collect_submodules('yt_dlp_ejs') + ['curl_cffi', 'cryptography']
datas = [('app/icon.png', 'app'), ('app/fonts', 'app/fonts')] + collect_data_files('yt_dlp_ejs')

# Record bundled yt-dlp/dependency versions for the in-app core updater,
# mirroring build.spec on Windows.
import yt_dlp.version as _ytv  # noqa: E402

os.makedirs('build', exist_ok=True)
with open('build/ytdlp_version.txt', 'w', encoding='utf-8') as _f:
    _f.write(_ytv.__version__)
datas.append(('build/ytdlp_version.txt', '.'))

_deps = {}
for _name in ('curl-cffi', 'websockets', 'requests', 'urllib3', 'certifi', 'brotli',
              'mutagen', 'pycryptodomex', 'cryptography'):
    try:
        _deps[_name] = _md.version(_name)
    except _md.PackageNotFoundError:
        pass
with open('build/bundled_deps.json', 'w', encoding='utf-8') as _f:
    json.dump(_deps, _f)
datas.append(('build/bundled_deps.json', '.'))

excludes = ['tkinter', 'unittest', 'pydoc', 'PySide6.QtNetwork', 'PySide6.QtQml',
            'PySide6.QtQuick', 'PySide6.QtSql', 'PySide6.QtTest', 'PySide6.QtXml',
            'PySide6.QtOpenGL', 'PySide6.QtPdf', 'PySide6.QtDBus',
            'PySide6.QtConcurrent', 'PySide6.QtPrintSupport']

binaries = [('pan/bin/pan-engine', '.')]
for _tool in ('ffmpeg', 'ffprobe'):
    _path = os.path.join('ffmpeg', _tool)
    if os.path.isfile(_path):
        binaries.append((_path, 'ffmpeg'))

_icon = 'build/AppIcon.icns' if os.path.isfile('build/AppIcon.icns') else 'app/icon.png'

a = Analysis(['main.py'], pathex=['.'], hiddenimports=hiddenimports, datas=datas,
             binaries=binaries, excludes=excludes)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='链接解析下载器',
          console=False, target_arch='arm64')
coll = COLLECT(exe, a.binaries, a.datas, name='链接解析下载器')
app = BUNDLE(
    coll,
    name='链接解析下载器.app',
    icon=_icon,
    bundle_identifier='com.videodownloader.linkdownloader',
    info_plist={
        'CFBundleDisplayName': '链接解析下载器',
        'CFBundleName': '链接解析下载器',
        'CFBundleShortVersionString': '2.7.0',
        'CFBundleVersion': '2.7.0',
        'LSMinimumSystemVersion': '13.0',
        'NSHighResolutionCapable': True,
        'NSDownloadsFolderUsageDescription': '把下载的文件保存到你选择的文件夹。',
        'NSDesktopFolderUsageDescription': '把下载的文件保存到你选择的文件夹。',
        'NSDocumentsFolderUsageDescription': '把下载的文件保存到你选择的文件夹。',
    },
)
