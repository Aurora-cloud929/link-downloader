"""通用加速下载：多连接分段下载 + 测速看门狗。

- 服务器支持断点续传（Range）时，把文件切成小块，用几个连接同时下载；
  每块都是一次新请求，也顺便绕开「单个连接越下越慢」的限速。
- 某个连接持续太慢（看门狗）：丢掉这条连接，从断点重新请求，并换到下一个候选地址。
- 有多个候选地址（如 B站 的官方 CDN 节点）时，先花一两秒测速，挑最快的用。
- 服务器不支持 Range 时退回普通单连接下载。

网络请求统一走传入的 urlopen(url, headers) —— 安卓/电脑版都传 yt-dlp 的 ydl.urlopen，
这样代理、Cookie、证书等设置和解析时完全一致。
"""
import collections
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

KB = 1024
MB = 1024 * KB


class Cancelled(Exception):
    pass


class DownloadFailed(Exception):
    pass


class RangeUnsupported(DownloadFailed):
    """探测时说支持分段，真下载时却不按分段给（返回 200 和整个文件）：调用方可以改用单连接下载"""


def _status(resp):
    return getattr(resp, 'status', None) or getattr(resp, 'code', None) or 200


def _header(resp, name):
    h = getattr(resp, 'headers', None)
    return (h.get(name) if h is not None else None) or ''


_CONTENT_RANGE = re.compile(r'bytes\s+(\d+)-(\d+)/(\d+|\*)', re.I)


def _check_range(resp, start, total):
    """206 回来的是不是要的那一段：起点和文件总大小都要对上，不然写进去的是别的位置（大小对、内容错）。
    没有 Content-Range 或格式看不懂时不拦（个别服务器不规范）。"""
    m = _CONTENT_RANGE.search(_header(resp, 'Content-Range'))
    if not m:
        return
    if int(m.group(1)) != start or (m.group(3) != '*' and total and int(m.group(3)) != total):
        raise DownloadFailed(f'服务器返回的分段位置不对（要 {start} 起，给的是 {m.group(0)}）')


def _http_code(err):
    for attr in ('status', 'code'):
        v = getattr(err, attr, None)
        if isinstance(v, int):
            return v
    resp = getattr(err, 'response', None)
    return getattr(resp, 'status', None) if resp is not None else None


# ---------------------------------------------------------------- 候选地址测速

def rank_urls(urls, headers, urlopen, probe_bytes=MB, timeout=4.0, is_cancelled=None):
    """并行请求每个地址的前 probe_bytes 字节，按实测速度从快到慢排序（失败的排最后）。"""
    urls = list(dict.fromkeys(u for u in urls if u))
    if len(urls) <= 1:
        return urls

    def probe(url):
        h = dict(headers or {})
        h['Range'] = f'bytes=0-{probe_bytes - 1}'
        t0 = time.monotonic()
        got = 0
        try:
            resp = urlopen(url, h)
            try:
                while got < probe_bytes and time.monotonic() - t0 < timeout:
                    if is_cancelled and is_cancelled():
                        break
                    block = resp.read(64 * KB)
                    if not block:
                        break
                    got += len(block)
            finally:
                resp.close()
        except Exception:  # noqa: BLE001 - 测速失败的地址直接排到最后
            return -1.0
        return got / max(time.monotonic() - t0, 1e-3)

    # 总时限：连不上的节点会一直卡到网络超时（20 秒），不等它，直接当作最慢
    pool = ThreadPoolExecutor(max_workers=min(6, len(urls)))
    futures = [pool.submit(probe, u) for u in urls]
    wait(futures, timeout=timeout + 1.5)
    pool.shutdown(wait=False, cancel_futures=True)
    speeds = [f.result() if f.done() and not f.cancelled() else -1.0 for f in futures]
    order = sorted(range(len(urls)), key=lambda i: -speeds[i])
    return [urls[i] for i in order]


# ---------------------------------------------------------------- 分段下载
#
# 和 AB Download Manager、我们自己的 Go 网盘引擎（pan/internal/engine/download.go）同一套做法：
# - 开始时按连接数把文件平均分成几段，每条连接负责一段；
# - 一条连接下完自己那段，就把别人剩下最多的那段从中间劈开、接走后一半（动态拆分），所有连接一直忙到最后；
# - 收尾时如果某条连接明显拖后腿（速度不到平均的 1/4，或者 2 秒没数据），空闲的连接把它剩下的整个接过来；
# - 某条连接一直很慢（看门狗）：断开、从断点换下一个候选地址重连（B站 PCDN → 官方节点）；
# - 进度（还没下完的各段）写进 state_path，暂停 / 出错后再下，只补没下完的部分（断点续传）。

_WAIT = object()
STEAL_MIN_AGE = 3.0         # 一条连接下了这么久以后才判断它是不是拖后腿
STEAL_IDLE = 2.0            # 这么久没收到数据算卡住
STEAL_MIN_BYTES = 64 * KB


class _Seg:
    """文件里 [start, end) 这一段，前 done 个字节已经写进文件。writing：正在写的数据的结束位置（拆分要从它之后劈）"""
    __slots__ = ('start', 'end', 'done', 'writing', 'busy', 'fetch_start', 'recv', 'last_recv')

    def __init__(self, start, end, done=0):
        self.start, self.end, self.done = start, end, done
        self.writing = 0
        self.busy = False
        self.fetch_start = 0.0
        self.recv = 0
        self.last_recv = 0.0

    def pos(self):
        return self.start + self.done

    def remaining(self):
        return self.end - self.pos()

    def splittable(self):
        return self.end - max(self.pos(), self.writing)


class _Slow(Exception):
    """看门狗：这条连接太慢，换线路"""


class FastDownloader:
    def __init__(self, urls, headers, path, urlopen, on_progress=None, is_cancelled=None,
                 connections=4, chunk_size=4 * MB, slow_bps=150 * KB, slow_window=8.0, total_hint=0,
                 state_path=None, min_split=1 * MB, max_request=0, adopt_partial=False, spread=0):
        self.urls = list(dict.fromkeys(u for u in urls if u))
        self.headers = {k: v for k, v in (headers or {}).items() if k.lower() not in ('range', 'cookie')}
        if not any(k.lower() == 'accept-encoding' for k in self.headers):
            # 不要压缩：分段的位置是按原始文件算的，压缩过的内容对不上（yt-dlp 自己的下载器也是这样）
            self.headers['Accept-Encoding'] = 'identity'
        self.path = path
        self.urlopen = urlopen
        self.on_progress = on_progress
        self.is_cancelled = is_cancelled or (lambda: False)
        self.connections = max(1, int(connections or 1))
        self.min_split = max(256 * KB, int(min_split or chunk_size or MB))     # 开始分段时每段至少这么大
        self.split_min = 256 * KB       # 收尾时还能再劈的最小粒度：剩下不到 2 × 256KB 的段不再劈
        self.slow_bps = slow_bps
        self.slow_window = slow_window
        self.state_path = state_path
        self.max_request = int(max_request or 0)       # 每次请求最多要这么多字节（0 = 不限；YouTube 一次要太多会被限速）
        # 没有进度文件、但 path 已经有一部分（比文件小）：是普通单连接下载（yt-dlp 自己的下载器）下了一半的，
        # 前面这些字节是好的，接着下剩下的（不然换成多连接后要从头下）
        self.adopt_partial = adopt_partial
        # 各连接从前几个候选地址轮流开始（0 = 全部候选地址轮流；1 = 都从第一个开始，适合已经测速排好序的地址）
        self.spread = int(spread or 0)
        self.total = int(total_hint or 0)
        self.done = 0
        self.fetched = 0                # 这一次 run() 实际从网上收到的字节（不算续传前已有的）
        self.switches = 0               # 看门狗换线次数（日志用）
        self.steals = 0                 # 动态拆分 / 接管次数（日志用）
        self._lock = threading.Lock()
        self._samples = collections.deque()   # (时间, 累计字节) 用来算速度
        self._last_report = 0.0
        self._last_save = 0.0
        self._error = None
        self._segs = []
        self._fatal = None
        self._alive = 0
        self._run_start = 0.0
        self._run_done = 0

    # ---------------------------------------------------------- 公共
    def run(self):
        if not self.urls:
            raise DownloadFailed('没有可用的下载地址')
        info = self._probe()
        if info and info['ranges'] and info['total'] > 0:
            self.total = info['total']
            self._ranged(info['url'])
        else:
            self._drop_state()
            self._single()
        self._report(force=True)
        return self.path

    # ---------------------------------------------------------- 探测
    def _probe(self):
        """用 Range: bytes=0-0 问服务器：文件多大、能不能断点续传；顺便拿到跳转后的真实地址。"""
        for i, url in enumerate(self.urls):
            h = dict(self.headers, Range='bytes=0-0')
            try:
                resp = self.urlopen(url, h)
            except Exception as e:  # noqa: BLE001
                self._error = e
                continue
            try:
                code = _status(resp)
                cr = _header(resp, 'Content-Range')
                m = re.search(r'/(\d+)', cr)
                final = getattr(resp, 'url', None) or url
                if code == 206 and m:
                    # 能用的地址放最前面；有跳转（如抖音播放接口 → CDN）时直接用跳转后的地址，省掉每块一次跳转
                    self.urls.pop(i)
                    self.urls[:0] = [final] if final == url else [final, url]
                    return {'ranges': True, 'total': int(m.group(1)), 'url': final}
                return {'ranges': False, 'total': int(_header(resp, 'Content-Length') or 0), 'url': final}
            finally:
                resp.close()
        if self._error:
            raise self._error
        return None

    # ---------------------------------------------------------- 进度
    def _report(self, force=False):
        now = time.monotonic()
        with self._lock:
            self._samples.append((now, self.done))
            while len(self._samples) > 2 and now - self._samples[0][0] > 3.0:
                self._samples.popleft()
            if not force and now - self._last_report < 0.3:
                return
            self._last_report = now
            t0, d0 = self._samples[0]
            speed = (self.done - d0) / (now - t0) if now - t0 > 0.2 else 0
            done, total = self.done, self.total
        if self.on_progress:
            self.on_progress(done, total, int(speed))
        self._save_state()

    def _check_cancel(self):
        if self.is_cancelled():
            raise Cancelled()

    # ---------------------------------------------------------- 续传进度文件
    def _load_state(self):
        if not self.state_path:
            return None
        if self.adopt_partial and not os.path.exists(self.state_path):
            try:
                size = os.path.getsize(self.path)
            except OSError:
                size = 0
            if 0 < size < self.total:
                os.truncate(self.path, self.total)      # 后面补成完整大小（空着的部分接下来多连接去下）
                return [_Seg(0, self.total, size)]
            return None
        try:
            with open(self.state_path, encoding='utf-8') as f:
                st = json.load(f)
            if int(st.get('total') or 0) != self.total or os.path.getsize(self.path) != self.total:
                return None
            segs = [_Seg(int(a), int(b), int(d)) for a, b, d in st.get('segments') or []]
            if any(not (0 <= s.start <= s.pos() <= s.end <= self.total) for s in segs):
                return None
            return segs
        except (OSError, ValueError, TypeError):
            return None

    def _save_state(self, force=False):
        if not self.state_path or not self._segs:
            return
        now = time.monotonic()
        with self._lock:
            if not force and now - self._last_save < 1.0:
                return
            self._last_save = now
            segs = [[s.start, s.end, s.done] for s in self._segs if s.remaining() > 0]
            total = self.total
        tmp = self.state_path + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump({'total': total, 'segments': segs}, f)
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def _drop_state(self):
        if self.state_path:
            for p in (self.state_path, self.state_path + '.tmp'):
                try:
                    os.remove(p)
                except OSError:
                    pass

    # ---------------------------------------------------------- 不支持 Range：单连接
    def _single(self):
        last_err = None
        for url in self.urls:
            self.done = 0
            try:
                resp = self.urlopen(url, dict(self.headers))
                try:
                    # 服务器给的 Content-Length 才是准数；total_hint 只是估算（如 filesize_approx），
                    # 不能拿来判断下没下完：实际 17 字节、估算 19 时，下完了也会报「下载不完整」
                    exact = int(_header(resp, 'Content-Length') or 0)
                    if exact:
                        self.total = exact
                    with open(self.path, 'wb') as f:
                        while True:
                            self._check_cancel()
                            block = resp.read(256 * KB)
                            if not block:
                                break
                            f.write(block)
                            with self._lock:
                                self.done += len(block)
                                self.fetched += len(block)
                            self._report()
                finally:
                    resp.close()
                if exact and self.done < exact:
                    raise DownloadFailed(f'下载不完整（{self.done}/{exact}）')
                if not exact:
                    self.total = self.done          # 不知道总大小：下完的就是全部
                return
            except Cancelled:
                raise
            except Exception as e:  # noqa: BLE001
                last_err = e
        raise last_err or DownloadFailed('下载失败')

    # ---------------------------------------------------------- 支持 Range：多连接分段
    def _ranged(self, first_url):
        total = self.total
        segs = self._load_state()
        if segs is None:
            with open(self.path, 'wb') as f:
                f.truncate(total)
            n = max(1, min(self.connections, total // self.min_split or 1))
            part = total // n
            segs = [_Seg(i * part, total if i == n - 1 else (i + 1) * part) for i in range(n)]
        self._segs = segs
        self.done = total - sum(s.remaining() for s in segs)
        self._run_start, self._run_done = time.monotonic(), self.done
        self._fatal = None
        n = min(self.connections, max(1, total // self.min_split))
        self._alive = n
        threads = [threading.Thread(target=self._worker, args=(i,), daemon=True, name=f'fastdl-{i}') for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self._save_state(force=True)
        if self._fatal:
            raise self._fatal
        if any(s.remaining() > 0 for s in self._segs):
            if self.is_cancelled():
                raise Cancelled()
            raise DownloadFailed(f'下载不完整（{self.done}/{total}）')
        self._drop_state()

    def _stopping(self):
        return self._fatal is not None or self.is_cancelled()

    def _claim(self):
        """领一段活：① 没人负责的段 ② 把剩余最多的段劈成两半、领后半段 ③ 接管拖后腿的连接剩下的部分
        ④ 都没有：还有段在下载时返回 _WAIT（等一会儿再看），全部下完返回 None"""
        with self._lock:
            busy = False
            for s in self._segs:
                if s.remaining() <= 0:
                    continue
                if not s.busy:
                    s.busy = True
                    return s
                busy = True
            if not busy:
                return None
            best = max((s for s in self._segs if s.busy), key=lambda s: s.splittable(), default=None)
            if best is not None and best.splittable() >= 2 * self.split_min:
                cur = best.end - best.splittable()
                mid = cur + best.splittable() // 2
                mid -= mid % (64 * KB)
                if mid > cur:
                    ns = _Seg(mid, best.end)
                    ns.busy = True
                    best.end = mid          # 原来那条连接下到 mid 就会自己停下
                    self._segs.append(ns)
                    self.steals += 1
                    return ns
            s = self._straggler()
            if s is not None:
                cur = s.end - s.splittable()
                ns = _Seg(cur, s.end)
                ns.busy = True
                s.end = cur                 # 慢连接写完手头这一块就停
                self._segs.append(ns)
                self.steals += 1
                return ns
            return _WAIT

    def _straggler(self):
        now = time.monotonic()
        elapsed = now - self._run_start
        if elapsed <= 0:
            return None
        avg = (self.done - self._run_done) / elapsed / max(1, self._alive)
        worst, worst_speed = None, 0.0
        for s in self._segs:
            if not s.busy or not s.fetch_start or s.splittable() < STEAL_MIN_BYTES:
                continue
            age = now - s.fetch_start
            if age < STEAL_MIN_AGE:
                continue
            speed = s.recv / age
            idle = now - (s.last_recv or s.fetch_start) > STEAL_IDLE
            if (idle or speed < avg / 4) and (worst is None or speed < worst_speed):
                worst, worst_speed = s, speed
        return worst

    def _release(self, seg):
        with self._lock:
            seg.busy = False
            seg.fetch_start = 0.0
            if seg.remaining() <= 0 and seg in self._segs:
                self._segs.remove(seg)

    def _worker(self, n):
        url_i = n % (min(self.spread, len(self.urls)) if self.spread else len(self.urls))  # 各连接从不同的候选地址开始
        window = self.slow_window
        failures = no_range = 0
        f = open(self.path, 'r+b', buffering=0)         # 不缓冲：写进去的就在系统里了，保存的进度不会比文件超前
        try:
            while True:
                if self._stopping():
                    return
                seg = self._claim()
                if seg is None:
                    return
                if seg is _WAIT:
                    time.sleep(0.25)
                    continue
                err = progressed = None
                try:
                    progressed = self._fetch(seg, f, self.urls[url_i % len(self.urls)], window)
                except Exception as e:  # noqa: BLE001
                    err = e
                self._release(seg)
                if err is None:
                    failures = 0
                    window = self.slow_window
                    continue
                if isinstance(err, Cancelled) or self._stopping():
                    return
                if isinstance(err, RangeUnsupported):
                    # 这个地址不按分段给：换下一个地址；所有地址都这样就停下，交给调用方改用单连接
                    no_range += 1
                    url_i += 1
                    if no_range >= len(self.urls):
                        with self._lock:
                            self._fatal = self._fatal or err
                        return
                    continue
                if isinstance(err, _Slow):
                    url_i += 1
                    self.switches += 1
                    window = min(window * 2, 60.0)      # 换了还慢：放宽判定，避免在慢网下反复重连
                    continue
                if progressed:
                    failures = 0
                failures += 1
                url_i += 1
                code = _http_code(err)
                with self._lock:
                    others = self._alive - 1
                    if (code in (403, 429, 503) and failures >= 2) or failures >= 8:
                        if others > 0:          # 服务器不喜欢太多连接：减少连接数，交给其余连接
                            self._alive -= 1
                            return
                        if failures >= (3 if code in (403, 404, 410) else 8):
                            self._fatal = err or DownloadFailed('连接反复中断')
                            return
                time.sleep(min(0.5 * failures, 3))
        finally:
            f.close()

    def _fetch(self, seg, f, url, window):
        """下载这一段剩下的部分，直到这段结束（可能被别的连接劈走了后半段）。返回是否收到了数据。"""
        now = time.monotonic()
        with self._lock:
            start, end = seg.pos(), seg.end
            seg.fetch_start, seg.recv, seg.last_recv = now, 0, now
        if start >= end:
            return False
        if self.max_request:
            end = min(end, start + self.max_request)    # 这次只要一块，下完这块再接着要（还是这条连接）
        resp = self.urlopen(url, dict(self.headers, Range=f'bytes={start}-{end - 1}'))
        got = 0
        try:
            if _status(resp) != 206:
                raise RangeUnsupported(f'服务器没有按分段返回（HTTP {_status(resp)}）')
            _check_range(resp, start, self.total)
            w_t, w_bytes = time.monotonic(), 0
            bs = 64 * KB
            while True:
                if self._stopping():
                    if self.is_cancelled():
                        raise Cancelled()
                    return got > 0
                t_read = time.monotonic()
                block = resp.read(bs)
                if not block:
                    break
                dt = time.monotonic() - t_read
                # 读取块大小自适应：慢时用小块（看门狗能及时发现），快时用大块（省 CPU）
                if dt > 0.4:
                    bs = 16 * KB
                elif dt < 0.05 and bs < 512 * KB:
                    bs *= 2
                with self._lock:
                    wpos = seg.pos()
                    n = min(len(block), seg.end - wpos, end - wpos)
                    if n > 0:
                        seg.writing = wpos + n
                if n <= 0:
                    break           # 这段的后半截被别的连接接走了，到头了
                f.seek(wpos)
                f.write(block[:n] if n < len(block) else block)
                now = time.monotonic()
                with self._lock:
                    seg.done += n
                    seg.writing = 0
                    seg.recv += n
                    seg.last_recv = now
                    self.done += n
                    self.fetched += n
                got += n
                w_bytes += n
                self._report()
                if n < len(block) or wpos + n >= end:
                    break
                # 看门狗：这条连接连续 window 秒都低于 slow_bps，而且还有别的线路可换 → 断开换线
                el = now - w_t
                if el >= window:
                    if w_bytes / el < self.slow_bps and len(self.urls) > 1 and seg.remaining() > 0:
                        raise _Slow()
                    w_t, w_bytes = now, 0
        finally:
            resp.close()
        if seg.remaining() > 0 and seg.pos() < end and not self._stopping():
            raise DownloadFailed('连接提前断开')
        return got > 0


def download(urls, headers, path, urlopen, **kw):
    return FastDownloader(urls, headers, path, urlopen, **kw).run()
