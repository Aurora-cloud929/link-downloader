"""（开发用，测试 Telegram 功能）在独立的数据目录里正常打开软件窗口（和已安装的软件互不影响），启动后自动粘贴链接、可选自动打开 Telegram 登录窗口。

用法：python tg_live.py <沙盒目录> [链接文字] [--login] [--dl <下载目录>]
关掉窗口就退出（沙盒里设置了「关闭时不缩小到托盘」）。
"""
import json
import os
import sys

box = os.path.abspath(sys.argv[1])
args = sys.argv[2:]
text = next((a for a in args if not a.startswith('--') and not os.path.isabs(a)), '')
os.environ['APPDATA'] = box
os.environ['LOCALAPPDATA'] = box
data = os.path.join(box, 'VideoDownloader')
os.makedirs(data, exist_ok=True)
cfg_path = os.path.join(data, 'config.json')
cfg = {}
if os.path.exists(cfg_path):
    cfg = json.load(open(cfg_path, encoding='utf-8'))
cfg['close_to_tray'] = False
cfg['tray_hint_shown'] = True
if '--dl' in args:
    cfg['download_dir'] = args[args.index('--dl') + 1]
json.dump(cfg, open(cfg_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
from PySide6.QtCore import QTimer  # noqa: E402

from app import gui  # noqa: E402

gui.MainWindow._check_app_update = lambda self, clean=True: None
_init = gui.MainWindow.__init__


def init(self, *a, **kw):
    _init(self, *a, **kw)
    tries = [0]

    def go():
        if not self.pan.alive and tries[0] < 100:
            tries[0] += 1
            QTimer.singleShot(200, go)
            return
        if text:
            self.composer.edit.setPlainText(text)
            self._parse_input()
        if '--login' in args:
            QTimer.singleShot(800, lambda: self.tg_login())
    QTimer.singleShot(500, go)


gui.MainWindow.__init__ = init
gui.run()
