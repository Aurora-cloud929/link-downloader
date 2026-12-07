"""B站 的视频列表：UP 主主页（投稿 / 合集 / 系列 / 公开收藏夹）、收藏夹、稍后再看，以及「我的收藏夹」。

和界面无关（电脑版、安卓版共用）。用 bilibili 模块里保存的登录信息请求 B站 接口：登录了就能看到自己的私密收藏夹。

一个列表 = 一个「来源」source：{'key', 'kind', 'label', 'title', 'count', ...}；load(source) 返回
[{'url', 'id', 'title', 'duration', 'invalid'?}]。match(url) 认出链接是哪种列表，collection(m) 把它做成选集窗口用的
{'kind', 'title', 'current': -1, 'entries', 'sources', 'source'}（entries 是当前来源的，切换来源时再 load）。

接口（2026-12 实测）：
- UP 主名字 / 投稿数   /x/web-interface/card?mid=
- 投稿视频            /x/space/wbi/arc/search（WBI 签名，每页最多 50；被风控时退回 /x/series/recArchivesByKeywords）
- 合集和系列          /x/polymer/web-space/seasons_series_list → seasons_archives_list / /x/series/archives
- 收藏夹列表          /x/v3/fav/folder/created/list-all?up_mid=（别人的只返回公开的；attr 最低位 = 私密）
- 收藏夹内容          /x/v3/fav/resource/list（每页最多 20；type 2 = 视频；失效视频 attr != 0）
- 收藏的合集 / 收藏夹  /x/v3/fav/folder/collected/list（type 21 = 合集，11 = 别人的收藏夹）
- 稍后再看            /x/v2/history/toview（要登录）
"""
import hashlib
import re
import threading
import time
import urllib.parse

from . import bilibili

API = 'https://api.bilibili.com'
MAX_ENTRIES = 1000          # 一个列表最多取多少个（和其它选集一样）

_MIXIN_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14,
              39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6,
              63, 57, 62, 11, 36, 20, 34, 44, 52]
# 投稿列表接口要的「浏览器指纹」参数（不带会报 -352 风控）：固定值即可
_DM = {'dm_img_list': '[]', 'dm_img_str': 'V2ViR0wgMS4wIChPcGVuR0wgRVMgMi4wIENocm9taXVtKQ',
       'dm_cover_img_str': 'QU5HTEUgKEludGVsLCBJbnRlbChSKSBVSEQgR3JhcGhpY3MgNjIwIERpcmVjdDNEMTEgdnNfNV8wIHBzXzVfMCwgRDN'
                           'EMTEpR29vZ2xlIEluYy4gKEludGVsKQ'}
_mixin = {'key': '', 'at': 0.0}
_lock = threading.Lock()


class ListError(Exception):
    pass


_ERRORS = {-101: '要先登录 B站（左下角头像菜单里扫码登录）', -352: 'B站暂时拦截了请求（风控），过一会儿再试',
           -412: 'B站暂时限制了访问（请求太频繁），过一会儿再试', -404: '列表不存在或已删除',
           11010: '收藏夹不存在或已删除', -403: '没有权限查看（私密收藏夹只有主人登录后能看）',
           53013: '对方设置了隐私，看不到这个列表'}


def _session(proxy=None):
    s = bilibili._session_with_cookies()
    proxy = (proxy or '').strip()
    if proxy:
        s.proxies = {'http': proxy, 'https': proxy}
    return s


def _wbi(s, params):
    with _lock:
        if not _mixin['key'] or time.time() - _mixin['at'] > 3600:
            nav = s.get(API + '/x/web-interface/nav', timeout=12).json().get('data') or {}
            img = nav.get('wbi_img') or {}
            lookup = ''.join(u.rpartition('/')[2].partition('.')[0] for u in (img.get('img_url', ''),
                                                                           img.get('sub_url', '')))
            if len(lookup) < 64:
                raise ListError('B站接口有变化，暂时拿不到列表（签名参数获取失败）')
            _mixin['key'] = ''.join(lookup[i] for i in _MIXIN_TAB)[:32]
            _mixin['at'] = time.time()
        key = _mixin['key']
    p = dict(params, wts=round(time.time()))
    p = {k: ''.join(ch for ch in str(v) if ch not in "!'()*") for k, v in sorted(p.items())}
    p['w_rid'] = hashlib.md5((urllib.parse.urlencode(p) + key).encode()).hexdigest()
    return p


def _get(s, path, params, sign=False, tries=3):
    """GET 接口返回 data；被限流（412 / -412）时等一会儿再试。"""
    last = None
    for attempt in range(tries):
        try:
            r = s.get(API + path, params=_wbi(s, params) if sign else params, timeout=15)
            if r.status_code == 412:
                raise ListError(_ERRORS[-412])
            j = r.json()
        except ListError as e:
            last = e
            time.sleep(2 + 3 * attempt)
            continue
        except Exception as e:  # noqa: BLE001 - 网络错误
            last = ListError(f'连不上 B站：{e.__class__.__name__}')
            time.sleep(1)
            continue
        code = j.get('code', 0)
        if code == 0:
            return j.get('data') or {}
        if code == -412 and attempt < tries - 1:
            time.sleep(2 + 3 * attempt)
            continue
        raise ListError(_ERRORS.get(code) or f'B站返回错误 {code}：{j.get("message") or ""}'.strip())
    raise last or ListError('B站没有响应')


# ---------------------------------------------------------------- 认链接

_SPACE = re.compile(r'space\.bilibili\.com/(\d+)', re.I)
_ML = re.compile(r'bilibili\.com/(?:medialist/(?:detail|play)/|list/)ml(\d+)', re.I)
_LISTS = re.compile(r'space\.bilibili\.com/(\d+)/lists/(\d+)', re.I)
_CHANNEL = re.compile(r'space\.bilibili\.com/(\d+)/channel/(collectiondetail|seriesdetail)\?(?:[^#]*&)?sid=(\d+)', re.I)


def is_short(url):
    host = (urllib.parse.urlparse(url).hostname or '').lower()
    return host in ('b23.tv', 'bili2233.cn', 'www.b23.tv')


def resolve_short(url, proxy=None):
    """b23.tv 短链接 → 跳转后的地址（不是列表的短链接返回原样，交给视频解析）"""
    try:
        r = _session(proxy).get(url, timeout=10, allow_redirects=True, stream=True)
        r.close()
        return r.url or url
    except Exception:  # noqa: BLE001
        return url


def match(url):
    """认出 B站 列表链接。返回 {'type': 'space'|'fav'|'season'|'series'|'watchlater', ...} 或 None（普通视频链接）"""
    u = url.strip()
    q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
    if re.search(r'bilibili\.com/(?:list/)?watchlater', u, re.I):
        return {'type': 'watchlater'}
    m = _ML.search(u)
    if m:
        return {'type': 'fav', 'fid': m.group(1)}
    m = _LISTS.search(u)
    if m:
        kind = (q.get('type') or ['season'])[0]
        return {'type': 'series' if kind == 'series' else 'season', 'mid': m.group(1), 'sid': m.group(2)}
    m = _CHANNEL.search(u)
    if m:
        return {'type': 'season' if m.group(2).lower() == 'collectiondetail' else 'series',
                'mid': m.group(1), 'sid': m.group(3)}
    m = _SPACE.search(u)
    if m:
        fid = (q.get('fid') or [''])[0]
        if fid.isdigit() and '/favlist' in u:
            if (q.get('ftype') or [''])[0] == 'collect' and (q.get('ctype') or ['21'])[0] == '21':
                return {'type': 'season', 'mid': m.group(1), 'sid': fid}
            return {'type': 'fav', 'fid': fid, 'mid': m.group(1)}
        return {'type': 'space', 'mid': m.group(1)}
    return None


# ---------------------------------------------------------------- 来源（列表）

def _video_entry(bvid, title, duration=None, invalid=False):
    e = {'url': f'https://www.bilibili.com/video/{bvid}/', 'id': bvid, 'title': title or bvid,
         'duration': duration or None}
    if invalid:
        e['invalid'] = True
    return e


def _dur(text):
    """「12:36」「1:02:03」→ 秒"""
    try:
        parts = [int(x) for x in str(text).split(':')]
    except ValueError:
        return None
    sec = 0
    for p in parts:
        sec = sec * 60 + p
    return sec or None


def _fav_source(f, owner=''):
    private = bool((f.get('attr') or 0) & 1)
    return {'key': f'fav:{f["id"]}', 'kind': '收藏夹', 'fid': str(f['id']), 'count': f.get('media_count') or 0,
            'title': f.get('title') or '', 'private': private,
            'label': f'收藏夹 · {f.get("title") or ""}' + ('（私密）' if private else '')}


def space_sources(mid, s=None):
    """UP 主主页：投稿视频 + 合集 + 系列 + 公开的收藏夹。返回 (UP 主名字, [来源])"""
    s = s or _session()
    card = _get(s, '/x/web-interface/card', {'mid': mid})
    name = (card.get('card') or {}).get('name') or f'UID {mid}'
    sources = [{'key': f'up:{mid}', 'kind': '投稿视频', 'mid': str(mid), 'title': name,
                'count': card.get('archive_count') or 0, 'label': '投稿视频'}]
    try:
        lists = _get(s, '/x/polymer/web-space/seasons_series_list', {'mid': mid, 'page_num': 1, 'page_size': 20})
        items = lists.get('items_lists') or {}
        for x in items.get('seasons_list') or []:
            m = x.get('meta') or {}
            if m.get('season_id'):
                sources.append({'key': f'season:{mid}:{m["season_id"]}', 'kind': '合集', 'mid': str(mid),
                                'sid': str(m['season_id']), 'title': m.get('name') or '', 'count': m.get('total') or 0,
                                'label': f'合集 · {m.get("name") or ""}'})
        for x in items.get('series_list') or []:
            m = x.get('meta') or {}
            if m.get('series_id'):
                sources.append({'key': f'series:{mid}:{m["series_id"]}', 'kind': '系列', 'mid': str(mid),
                                'sid': str(m['series_id']), 'title': m.get('name') or '', 'count': m.get('total') or 0,
                                'label': f'系列 · {m.get("name") or ""}'})
    except ListError:
        pass            # 合集 / 系列读不到不影响投稿列表
    try:
        favs = _get(s, '/x/v3/fav/folder/created/list-all', {'up_mid': mid})
        sources += [_fav_source(f) for f in favs.get('list') or [] if f.get('id')]
    except ListError:
        pass
    return name, sources


def my_sources(s=None):
    """登录账号自己的：全部收藏夹（含私密）、收藏的合集 / 别人的收藏夹、稍后再看。返回 (账号名, [来源])"""
    if not bilibili.is_logged_in():
        raise ListError(_ERRORS[-101])
    s = s or _session()
    nav = _get(s, '/x/web-interface/nav', {})
    if not nav.get('isLogin'):
        raise ListError('B站 登录已过期：左下角头像菜单里重新扫码登录')
    mid, name = nav.get('mid'), nav.get('uname') or '我'
    favs = _get(s, '/x/v3/fav/folder/created/list-all', {'up_mid': mid})
    sources = [_fav_source(f) for f in favs.get('list') or [] if f.get('id')]
    try:
        pn = 1
        while pn <= 5:
            col = _get(s, '/x/v3/fav/folder/collected/list', {'up_mid': mid, 'pn': pn, 'ps': 20, 'platform': 'web'})
            for f in col.get('list') or []:
                if f.get('type') == 21 and f.get('id'):          # 收藏的合集
                    sources.append({'key': f'season:{f.get("mid") or 0}:{f["id"]}', 'kind': '合集',
                                    'mid': str(f.get('mid') or ''), 'sid': str(f['id']), 'title': f.get('title') or '',
                                    'count': f.get('media_count') or 0,
                                    'label': f'收藏的合集 · {f.get("title") or ""}'})
                elif f.get('type') == 11 and f.get('id'):        # 收藏的别人的收藏夹
                    src = _fav_source(f)
                    src['label'] = f'收藏的收藏夹 · {f.get("title") or ""}'
                    sources.append(src)
            if not col.get('has_more'):
                break
            pn += 1
    except ListError:
        pass
    try:
        tv = _get(s, '/x/v2/history/toview', {'ps': 1})
        sources.append({'key': 'watchlater', 'kind': '稍后再看', 'title': '稍后再看', 'count': tv.get('count') or 0,
                        'label': '稍后再看'})
    except ListError:
        pass
    return name, sources


def load(source, s=None, should_stop=None, limit=MAX_ENTRIES):
    """读出一个来源里的视频。返回 [{'url', 'id', 'title', 'duration', 'invalid'?}]"""
    s = s or _session()
    kind = source.get('kind')
    out = []

    def stop():
        return bool(should_stop and should_stop())

    if kind == '投稿视频':
        mid = source['mid']
        pn = 1
        try:
            while len(out) < limit and not stop():
                d = _get(s, '/x/space/wbi/arc/search', {'mid': mid, 'ps': 50, 'pn': pn, 'order': 'pubdate',
                                                        'platform': 'web', **_DM}, sign=True)
                vlist = (d.get('list') or {}).get('vlist') or []
                out += [_video_entry(v['bvid'], v.get('title'), _dur(v.get('length'))) for v in vlist if v.get('bvid')]
                total = (d.get('page') or {}).get('count') or 0
                if total:
                    source['count'] = total     # 主页「投稿」里的个数（名片接口给的总数还算上了直播回放等）
                if not vlist or len(out) >= total:
                    break
                pn += 1
        except ListError:
            if out:
                raise
            # 投稿接口被风控：换一个不要签名的接口（列出全部稿件，包括直播回放）
            pn = 1
            while len(out) < limit and not stop():
                d = _get(s, '/x/series/recArchivesByKeywords', {'mid': mid, 'keywords': '', 'ps': 100, 'pn': pn})
                arcs = d.get('archives') or []
                out += [_video_entry(a['bvid'], a.get('title'), a.get('duration')) for a in arcs if a.get('bvid')]
                if not arcs or len(out) >= ((d.get('page') or {}).get('total') or 0):
                    break
                pn += 1
    elif kind == '合集':
        pn = 1
        while len(out) < limit and not stop():
            d = _get(s, '/x/polymer/web-space/seasons_archives_list',
                     {'mid': source.get('mid') or 0, 'season_id': source['sid'], 'page_num': pn, 'page_size': 100,
                      'sort_reverse': 'false'})
            arcs = d.get('archives') or []
            out += [_video_entry(a['bvid'], a.get('title'), a.get('duration')) for a in arcs if a.get('bvid')]
            page = d.get('page') or {}
            if not arcs or len(out) >= (page.get('total') or 0):
                break
            pn += 1
    elif kind == '系列':
        pn = 1
        while len(out) < limit and not stop():
            d = _get(s, '/x/series/archives', {'mid': source['mid'], 'series_id': source['sid'], 'pn': pn, 'ps': 100,
                                               'sort': 'desc'})
            arcs = d.get('archives') or []
            out += [_video_entry(a['bvid'], a.get('title'), a.get('duration')) for a in arcs if a.get('bvid')]
            page = d.get('page') or {}
            if not arcs or len(out) >= (page.get('total') or 0):
                break
            pn += 1
    elif kind == '收藏夹':
        pn = 1
        while len(out) < limit and not stop():
            d = _get(s, '/x/v3/fav/resource/list', {'media_id': source['fid'], 'pn': pn, 'ps': 20, 'platform': 'web'})
            if pn == 1 and d.get('info'):
                source.setdefault('title', (d['info'] or {}).get('title') or '')
                source['count'] = (d['info'] or {}).get('media_count') or source.get('count') or 0
            for m in d.get('medias') or []:
                if m.get('type') != 2 or not m.get('bvid'):
                    continue            # 音频、课程等不是视频
                out.append(_video_entry(m['bvid'], m.get('title'), m.get('duration'), invalid=m.get('attr', 0) != 0))
            if not d.get('has_more'):
                break
            pn += 1
    elif kind == '稍后再看':
        d = _get(s, '/x/v2/history/toview', {'ps': 1000})
        out = [_video_entry(v['bvid'], v.get('title'), v.get('duration')) for v in d.get('list') or [] if v.get('bvid')]
    else:
        raise ListError(f'不认识的列表：{kind}')
    return out[:limit]


def _fav_info(s, fid):
    d = _get(s, '/x/v3/fav/resource/list', {'media_id': fid, 'pn': 1, 'ps': 1, 'platform': 'web'})
    info = d.get('info') or {}
    return {'key': f'fav:{fid}', 'kind': '收藏夹', 'fid': str(fid), 'title': info.get('title') or '',
            'count': info.get('media_count') or 0, 'label': f'收藏夹 · {info.get("title") or ""}',
            'owner': (info.get('upper') or {}).get('name') or '', 'private': bool((info.get('attr') or 0) & 1)}


def collection(m, proxy=None, should_stop=None):
    """match() 的结果 → 选集窗口用的列表（第一个来源已经读好）。"""
    s = _session(proxy)
    t = m['type']
    if t == 'space':
        name, sources = space_sources(m['mid'], s)
        kind, title = 'UP 主', name
    elif t == 'fav':
        src = _fav_info(s, m['fid'])
        sources = [src]
        kind, title = '收藏夹', src['title'] + (f'（{src["owner"]}）' if src.get('owner') else '')
    elif t in ('season', 'series'):
        kind = '合集' if t == 'season' else '系列'
        sources = [{'key': f'{t}:{m.get("mid") or 0}:{m["sid"]}', 'kind': kind, 'mid': m.get('mid') or '0',
                    'sid': m['sid'], 'title': '', 'count': 0, 'label': kind}]
        title = ''
        if t == 'season':
            try:
                d = _get(s, '/x/polymer/web-space/seasons_archives_list',
                         {'mid': m.get('mid') or 0, 'season_id': m['sid'], 'page_num': 1, 'page_size': 1})
                title = (d.get('meta') or {}).get('name') or ''
            except ListError:
                pass
        else:
            try:
                d = _get(s, '/x/series/series', {'series_id': m['sid']})
                title = (d.get('meta') or {}).get('name') or ''
            except ListError:
                pass
        sources[0]['title'] = title
    elif t == 'watchlater':
        if not bilibili.is_logged_in():
            raise ListError(_ERRORS[-101])
        sources = [{'key': 'watchlater', 'kind': '稍后再看', 'title': '稍后再看', 'count': 0, 'label': '稍后再看'}]
        kind, title = '稍后再看', '我的稍后再看'
    else:
        raise ListError('不认识的 B站 链接')
    # pkey：解析记录用的唯一键（同一个主页 / 收藏夹只留一条记录，链接后面的 spm 等参数不同也算同一个）
    pkey = {'space': f'bililist:space:{m.get("mid")}', 'fav': f'bililist:fav:{m.get("fid")}',
            'watchlater': 'bililist:watchlater'}.get(t) or f'bililist:{t}:{m.get("sid")}'
    uploader = title if t == 'space' else sources[0].get('owner') or ''
    return _with_entries({'kind': kind, 'title': title, 'current': -1, 'sources': sources, 'platform': 'B站',
                          'pkey': pkey, 'uploader': uploader}, sources[0], s, should_stop)


def my_collection(proxy=None, should_stop=None):
    """「我的收藏夹」：自己的收藏夹 / 收藏的合集 / 稍后再看，先显示第一个（默认收藏夹）"""
    s = _session(proxy)
    name, sources = my_sources(s)
    if not sources:
        raise ListError('这个账号还没有收藏夹')
    return _with_entries({'kind': '我的收藏', 'title': name, 'current': -1, 'sources': sources}, sources[0], s,
                         should_stop)


def _with_entries(col, source, s, should_stop=None):
    col['source'] = source['key']
    col['entries'] = load(source, s, should_stop)
    source['loaded'] = len(col['entries'])
    return col


def switch(col, key, proxy=None, should_stop=None):
    """选集窗口里换了来源：读出那个来源的视频，换掉 col['entries']。返回新的 entries"""
    src = next((x for x in col.get('sources') or [] if x['key'] == key), None)
    if src is None:
        raise ListError('没有这个列表')
    entries = load(src, _session(proxy), should_stop)
    col['source'], col['entries'] = key, entries
    src['loaded'] = len(entries)
    return entries
