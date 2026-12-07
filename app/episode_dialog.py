"""选集窗口：从合集 / 分P / 播放列表里勾选要下载的视频。

B站 UP 主主页、「我的收藏夹」这类有好几个列表的（col['sources']），顶部多一个下拉框切换列表：
切换时在后台读取（loader(col, key) → entries），在不同列表里勾选的视频会累积起来一起加入解析。
"""
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout,
)

from .ui import Combo


def _dur(sec):
    if not sec:
        return ''
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m:02d}:{s:02d}'


class EpisodeDialog(QDialog):
    _loaded = Signal(str, object, str)          # 来源 key, entries, 错误

    def __init__(self, col, existing_urls=(), parent=None, loader=None):
        super().__init__(parent)
        self.col = col
        self.loader = loader
        self.auto_download = False
        self.selected = []
        self.picked = {}                # url → entry：勾选过的（跨列表累积）
        self.existing = set(existing_urls)
        self.entries = col['entries']
        self._loading = None
        self._loaded.connect(self._on_loaded)
        cur = col.get('current', -1)
        self.setWindowTitle('选集')
        self.resize(680, 640)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 12)
        self.head = QLabel()
        self.head.setObjectName('sectionTitle')
        self.head.setWordWrap(True)
        v.addWidget(self.head)
        self.sources = None
        if len(col.get('sources') or []) > 1:
            self.sources = Combo()
            for src in col['sources']:
                n = src.get('count')
                self.sources.addItem(f'{src["label"]}' + (f'（{n}）' if n else ''), src['key'])
            idx = self.sources.findData(col.get('source'))
            self.sources.setCurrentIndex(max(0, idx))
            self.sources.setToolTip('换一个列表：在不同列表里勾选的视频会一起加入解析')
            self.sources.currentIndexChanged.connect(self._switch)
            v.addWidget(self.sources)
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索标题…')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        v.addWidget(self.search)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.after_btn = None
        for text, slot in (('全选', lambda: self._set_all(True)), ('全不选', lambda: self._set_all(False)),
                           ('反选', self._invert), ('当前之后全部', self._after_current)):
            b = QPushButton(text)
            b.setObjectName('small')
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(slot)
            if text == '当前之后全部':
                self.after_btn = b
                b.setEnabled(cur >= 0)
            bar.addWidget(b)
        bar.addStretch(1)
        self.count = QLabel()
        self.count.setObjectName('meta')
        bar.addWidget(self.count)
        v.addLayout(bar)

        self.list = QListWidget()
        self.list.setUniformItemSizes(True)
        self.list.itemChanged.connect(self._item_changed)
        self.list.itemDoubleClicked.connect(self._toggle)
        v.addWidget(self.list, 1)

        foot = QHBoxLayout()
        self.auto = QCheckBox('解析完自动下载（按输入框下方「清晰度」的设置）')
        self.auto.setChecked(True)
        foot.addWidget(self.auto)
        foot.addStretch(1)
        cancel = QPushButton('取消')
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton('加入解析')
        self.ok.setObjectName('primary')
        self.ok.clicked.connect(self._accept)
        for b in (cancel, self.ok):
            b.setCursor(Qt.PointingHandCursor)
            foot.addWidget(b)
        v.addLayout(foot)
        self._fill(self.entries, cur)

    # ------------------------------------------------------------ 列表
    def _source(self):
        key = self.col.get('source')
        return next((s for s in self.col.get('sources') or [] if s['key'] == key), None)

    def _set_head(self, loading=False):
        col = self.col
        src = self._source()
        if src is not None and self.sources is not None:
            text = f'{col["kind"]}：{col.get("title") or "未命名"}　·　{src["label"]}'
        else:
            text = f'{col["kind"]}：{col.get("title") or "未命名"}'
        if loading:
            text += '　（正在读取…）'
        else:
            bad = sum(1 for e in self.entries if e.get('invalid'))
            text += f'　（共 {len(self.entries)} 个视频' + (f'，{bad} 个已失效' if bad else '') + '）'
        self.head.setText(text)

    def _fill(self, entries, cur=-1):
        self.entries = entries
        self.list.blockSignals(True)
        self.list.clear()
        width = len(str(len(entries)))
        for i, e in enumerate(entries):
            mark = '　·　当前' if i == cur else ''
            bad = e.get('invalid')
            text = f'{i + 1:0{width}d}　{e["title"]}' + (f'　·　{_dur(e.get("duration"))}' if e.get('duration') else '') \
                + ('　·　已失效' if bad else '') + mark
            item = QListWidgetItem(text)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if e['url'] in self.picked else Qt.Unchecked)
            item.setData(Qt.UserRole, i)
            if e['url'] in self.existing or i == cur:
                # 已在解析列表里（包括当前这个）：不重复添加
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
                item.setToolTip('已经在解析结果里了')
            elif bad:
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
                item.setToolTip('这个视频已经失效（被删除或下架），没法下载')
            self.list.addItem(item)
        self.list.blockSignals(False)
        if 0 <= cur < self.list.count():
            self.list.scrollToItem(self.list.item(cur), QListWidget.PositionAtCenter)
        if self.after_btn is not None:
            self.after_btn.setEnabled(cur >= 0)
        self._filter(self.search.text())
        self._set_head()
        self._update_count()

    def _switch(self, idx):
        key = self.sources.itemData(idx)
        if key is None or key == self.col.get('source') and self._loading is None:
            return
        if self.loader is None:
            return
        self._loading = key
        self.list.setEnabled(False)
        self.col['source'] = key
        self._set_head(loading=True)

        def work():
            try:
                entries = self.loader(self.col, key)
                self._loaded.emit(key, entries, '')
            except Exception as e:  # noqa: BLE001
                self._loaded.emit(key, None, str(e) or e.__class__.__name__)
        threading.Thread(target=work, daemon=True).start()

    def _on_loaded(self, key, entries, error):
        if key != self._loading:
            return              # 读的时候又换了别的列表
        self._loading = None
        self.list.setEnabled(True)
        if error:
            self.entries = []
            self.list.clear()
            self.head.setText(f'读取失败：{error}')
            return
        src = self._source()
        if src is not None and self.sources is not None:
            # 个数以实际读到的为准（下拉框里显示的是接口给的总数）
            i = self.sources.findData(key)
            if i >= 0:
                self.sources.setItemText(i, f'{src["label"]}（{src.get("count") or len(entries)}）')
        self._fill(entries)

    def _items(self, visible_only=True):
        for i in range(self.list.count()):
            it = self.list.item(i)
            if not (it.flags() & Qt.ItemIsEnabled):
                continue
            if visible_only and it.isHidden():
                continue
            yield it

    def _sync(self, it):
        e = self.entries[it.data(Qt.UserRole)]
        if it.checkState() == Qt.Checked:
            self.picked[e['url']] = e
        else:
            self.picked.pop(e['url'], None)

    def _item_changed(self, it):
        self._sync(it)
        self._update_count()

    def _bulk(self, fn, visible_only=True):
        self.list.blockSignals(True)
        for it in self._items(visible_only):
            it.setCheckState(fn(it))
            self._sync(it)
        self.list.blockSignals(False)
        self._update_count()

    def _set_all(self, on):
        self._bulk(lambda it: Qt.Checked if on else Qt.Unchecked)

    def _invert(self):
        self._bulk(lambda it: Qt.Unchecked if it.checkState() == Qt.Checked else Qt.Checked)

    def _after_current(self):
        cur = self.col.get('current', -1)
        self._bulk(lambda it: Qt.Checked if it.data(Qt.UserRole) > cur else Qt.Unchecked, visible_only=False)

    def _toggle(self, it):
        if it.flags() & Qt.ItemIsEnabled:
            it.setCheckState(Qt.Unchecked if it.checkState() == Qt.Checked else Qt.Checked)

    def _filter(self, text):
        text = text.strip().lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(bool(text) and text not in it.text().lower())

    def _checked(self):
        return list(self.picked.values())

    def _update_count(self):
        sel = self._checked()
        total = sum(e.get('duration') or 0 for e in sel)
        self.count.setText(f'已选 {len(sel)} 个' + (f'，共 {_dur(total)}' if total else ''))
        self.ok.setText(f'加入解析（{len(sel)}）' if sel else '加入解析')
        self.ok.setEnabled(bool(sel))

    def _accept(self):
        self.selected = self._checked()
        self.auto_download = self.auto.isChecked()
        self.accept()
