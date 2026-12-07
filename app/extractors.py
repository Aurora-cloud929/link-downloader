"""yt-dlp 内置提取器不支持（或需要 cookies）的平台：抖音、快手。

作为普通的 yt-dlp InfoExtractor 实现，下载、进度、重试等流程与其它站点完全一致。
"""
import re
import struct

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import (
    ExtractorError,
    determine_ext,
    int_or_none,
    js_to_json,
    traverse_obj,
    url_or_none,
)

MOBILE_UA = ('Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 '
             '(KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1')
ANDROID_UA = ('Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36')
DESKTOP_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36')

_CODEC_NAMES = {b'avc1': 'h264', b'avc3': 'h264', b'hvc1': 'h265', b'hev1': 'h265',
                b'av01': 'av1', b'vp09': 'vp9'}


# ---------------------------------------------------------------- 图文（图片帖）
#
# 一个图文帖 = 一张卡片：info 里的 vd_gallery 是图片列表，core.build_options 据此给出「全部 N 张图片」等选项，
# 下载由 core.DownloadManager._download_gallery 自己做（不走 yt-dlp 的格式选择）。
# formats 里放一个占位格式（第一张图），只为让 yt-dlp 解析阶段的格式选择不报错：
# 不能写 vcodec/acodec='none'——yt-dlp 的默认选择（bv*+ba/b）会把这种格式全部滤掉，报「Requested format is not available」
# （以前抖音图文就是这样失败的）。背景音乐是普通的音频格式，照常出现在「仅音频」选项里。

GALLERY_FORMAT = 'gallery'


def image_ext(url, default='jpg'):
    """从图片地址猜扩展名（jpeg 统一写 jpg）。"""
    m = re.search(r'\.(jpe?g|png|webp|gif|heic|avif)(?:[?#~]|$)', url or '', re.I) or \
        re.search(r'[?&]format=(jpe?g|png|webp|gif)', url or '', re.I)
    ext = (m.group(1).lower() if m else default)
    return 'jpg' if ext == 'jpeg' else ext


def gallery_info(info, images, music=None):
    """把图片列表做成「图文」结果。
    images：[{'url', 'ext', 'width', 'height', 'alt_urls'?: [备用地址], 'http_headers'?, 'live'?: {'url', 'ext'}}]
    music：背景音乐（yt-dlp 格式 dict，可选）"""
    images = [dict(img) for img in images if img.get('url')]
    if not images:
        raise ExtractorError('图文作品中没有找到图片', expected=True)
    for img in images:
        img.setdefault('ext', image_ext(img['url']))
    first = images[0]
    placeholder = {'format_id': GALLERY_FORMAT, 'url': first['url'], 'ext': first['ext'], 'format_note': '图文',
                   'width': first.get('width'), 'height': first.get('height')}
    if first.get('http_headers'):
        placeholder['http_headers'] = first['http_headers']
    out = dict(info)
    music = [m for m in (music if isinstance(music, list) else [music]) if m]
    out.update({'vd_gallery': images, 'formats': [placeholder] + music,
                'thumbnail': info.get('thumbnail') or first['url']})
    return out


def probe_mp4_header(data):
    """从 MP4 文件开头的若干字节中解析视频轨的宽、高和编码（moov 前置时有效）。"""
    width = height = codec = None
    pos = 0
    while True:
        pos = data.find(b'tkhd', pos)
        if pos < 4 or pos + 92 > len(data):
            break
        base = pos - 4  # box 起点
        version = data[base + 8]
        off = base + 8 + 4 + (32 if version == 1 else 20) + 16
        if off + 44 > len(data):
            break
        matrix_a, matrix_b = struct.unpack('>ii', data[off:off + 8])
        w, h = struct.unpack('>II', data[off + 36:off + 44])
        w, h = w >> 16, h >> 16
        if w and h:
            if matrix_a == 0 and matrix_b != 0:  # 旋转 90/270 度
                w, h = h, w
            width, height = w, h
            break
        pos += 4
    pos = 0
    while True:
        pos = data.find(b'stsd', pos)
        if pos < 4 or pos + 20 > len(data):
            break
        codec = _CODEC_NAMES.get(data[pos + 16:pos + 20])
        if codec:
            break
        pos += 4
    return width, height, codec


class DouyinShareIE(InfoExtractor):
    IE_NAME = 'douyin:share'
    IE_DESC = '抖音（分享页解析，免 cookies）'
    _VALID_URL = r'''(?x)https?://(?:
        v\.douyin\.com/[\w-]+|
        (?:www\.|m\.)?(?:ies)?douyin\.com/(?:share/)?(?:video|note|slides)/\d+|
        (?:www\.)?douyin\.com/[^?#]*\?(?:[^#]*&)?modal_id=\d+
    )'''
    _HEADERS = {'User-Agent': MOBILE_UA, 'Referer': 'https://www.douyin.com/'}
    # 由低到高探测；ratio=default 返回作者上传的原始文件
    _RATIOS = ('540p', '720p', '1080p', 'default')

    def _real_extract(self, url):
        aweme_id = self._search_regex(
            (r'/(?:video|note|slides)/(\d+)', r'[?&]modal_id=(\d+)'), url, 'id', default=None)
        if not aweme_id:
            urlh = self._request_webpage(url, None, '解析短链接', headers=self._HEADERS)
            aweme_id = self._search_regex(
                (r'/(?:video|note|slides)/(\d+)', r'[?&]modal_id=(\d+)'), urlh.url, 'id')

        item = self._fetch_item(aweme_id)
        title = ' '.join((item.get('desc') or '').split()) or f'抖音_{aweme_id}'     # 文案里的换行合成空格
        info = {
            'id': aweme_id,
            'title': title,
            'description': item.get('desc'),
            'uploader': traverse_obj(item, ('author', 'nickname')),
            'uploader_id': traverse_obj(item, ('author', ('unique_id', 'short_id')), get_all=False),
            'timestamp': int_or_none(item.get('create_time')),
            'like_count': int_or_none(traverse_obj(item, ('statistics', 'digg_count'))),
            'comment_count': int_or_none(traverse_obj(item, ('statistics', 'comment_count'))),
            'webpage_url': f'https://www.douyin.com/video/{aweme_id}',
        }

        images = item.get('images')
        if images:
            return gallery_info(info, [img for img in map(self._image, images) if img], self._music(item))

        video = item.get('video') or {}
        info.update({
            'duration': (int_or_none(video.get('duration')) or 0) / 1000 or None,
            'thumbnail': traverse_obj(video, ('cover', 'url_list', 0, {url_or_none})),
            'formats': self._extract_formats(aweme_id, video),
        })
        return info

    def _image(self, img):
        """图文里的一张图：url_list 里有 webp 和 jpeg 几个版本（同样的分辨率），用 jpeg（兼容性好），其余做备用。
        实况图（Live Photo）另外带一段短视频。"""
        urls = [u for u in img.get('url_list') or [] if url_or_none(u)]
        if not urls:
            return None
        jpeg = [u for u in urls if image_ext(u) == 'jpg']
        main = (jpeg or urls)[-1]
        out = {'url': main, 'ext': image_ext(main), 'alt_urls': [u for u in urls if u != main],
               'width': int_or_none(img.get('width')), 'height': int_or_none(img.get('height')),
               'http_headers': self._HEADERS}
        live = traverse_obj(img, ('video', 'play_addr', 'url_list', 0, {url_or_none}))
        if live:
            out['live'] = {'url': live.replace('/playwm/', '/play/'), 'ext': 'mp4'}
        return out

    @staticmethod
    def _music(item):
        """图文的背景音乐（没有配乐时抖音给的是一段静音，不算）。"""
        url = traverse_obj(item, ('music', 'play_url', 'url_list', 0, {url_or_none}))
        if not url:
            return None
        return {'format_id': 'music', 'url': url, 'ext': 'mp3' if '.mp3' in url else 'm4a', 'vcodec': 'none',
                'acodec': 'mp3' if '.mp3' in url else 'aac', 'format_note': '背景音乐',
                'track': traverse_obj(item, ('music', 'title', {str})),
                'duration': int_or_none(traverse_obj(item, ('music', 'duration')))}

    def _fetch_item(self, aweme_id):
        page_url = f'https://www.iesdouyin.com/share/video/{aweme_id}/'
        # 分享页的反爬脚本会写入 gfkadpd，并依赖服务端下发的 ttwid
        self._set_cookie('.iesdouyin.com', 'gfkadpd', '1243,16720')
        last_res = None
        for attempt in range(3):
            webpage = self._download_webpage(
                page_url, aweme_id, f'下载分享页 ({attempt + 1})', headers=self._HEADERS)
            data = self._search_json(
                r'window\._ROUTER_DATA\s*=', webpage, 'router data', aweme_id, default={})
            res = traverse_obj(data, ('loaderData', ..., 'videoInfoRes', {dict}), get_all=False)
            if res:
                last_res = res
                item = traverse_obj(res, ('item_list', 0, {dict}))
                if item:
                    return item
                break
        reason = traverse_obj(last_res, ('filter_list', 0, ('detail_msg', 'filter_reason')), get_all=False)
        raise ExtractorError(f'抖音未返回作品数据{"：" + reason if reason else "（可能已删除或设为私密）"}',
                             expected=True)

    def _extract_formats(self, aweme_id, video):
        uri = traverse_obj(video, ('play_addr', 'uri'))
        src_w, src_h = int_or_none(video.get('width')), int_or_none(video.get('height'))
        if not uri:
            play = traverse_obj(video, ('play_addr', 'url_list', 0, {url_or_none}))
            if not play:
                raise ExtractorError('没有找到视频地址', expected=True)
            return [{'url': play.replace('/playwm/', '/play/'), 'format_id': 'default', 'ext': 'mp4',
                     'width': src_w, 'height': src_h, 'http_headers': self._HEADERS}]

        formats, seen_sizes = [], {}
        for ratio in self._RATIOS:
            play_url = f'https://aweme.snssdk.com/aweme/v1/play/?video_id={uri}&ratio={ratio}&line=0'
            urlh = self._request_webpage(
                play_url, aweme_id, f'探测清晰度 {ratio}', fatal=False,
                headers={**self._HEADERS, 'Range': 'bytes=0-65535'})
            if not urlh:
                continue
            size = int_or_none(self._search_regex(
                r'/(\d+)$', urlh.headers.get('Content-Range') or '', 'size', default=None))
            head = urlh.read()
            width, height, vcodec = probe_mp4_header(head)
            if size and size in seen_sizes:
                # 同一个文件（请求的清晰度不存在时服务器会回落到别的档位），原画优先标注
                if ratio == 'default':
                    seen_sizes[size]['format_note'] = '原画'
                    seen_sizes[size]['format_id'] = 'original'
                continue
            if ratio == 'default' and not (width and height):
                width, height = src_w, src_h
            fmt = {
                'url': play_url,
                'format_id': 'original' if ratio == 'default' else ratio,
                'format_note': '原画' if ratio == 'default' else None,
                'ext': 'mp4',
                'width': width,
                'height': height,
                'vcodec': vcodec,
                'acodec': 'aac',
                'filesize': size,
                'http_headers': self._HEADERS,
            }
            formats.append(fmt)
            if size:
                seen_sizes[size] = fmt
        if not formats:
            raise ExtractorError('无法获取视频地址', expected=True)
        for f in formats:
            f['quality'] = (min(f['width'], f['height']) if f.get('width') and f.get('height') else 0)
        return formats


class KuaishouShareIE(InfoExtractor):
    IE_NAME = 'kuaishou:share'
    IE_DESC = '快手'
    _VALID_URL = r'''(?x)https?://(?:
        (?:v\.kuaishou\.com|v\.kuaishouapp\.com)/[\w-]+|
        (?:www\.)?kuaishou\.com/(?:f/[\w-]+|short-video/\w+)|
        (?:v\.m\.chenzhongtech\.com|m\.gifshow\.com|c\.kuaishou\.com|v\.m\.kuaishou\.com)/fw/photo/\w+
    )'''
    _HEADERS = {'User-Agent': DESKTOP_UA, 'Referer': 'https://www.kuaishou.com/'}

    def _real_extract(self, url):
        page_url = url
        if '/short-video/' not in url:
            urlh = self._request_webpage(url, None, '解析短链接', headers=self._HEADERS)
            page_url = urlh.url
        photo_id = self._search_regex(
            (r'/short-video/(\w+)', r'/photo/(\w+)', r'[?&]photoId=(\w+)'), page_url, 'photo id')
        if '/short-video/' not in page_url:
            page_url = f'https://www.kuaishou.com/short-video/{photo_id}'

        webpage = self._download_webpage(page_url, photo_id, '下载视频页', headers=self._HEADERS, fatal=False) or ''
        state = self._search_json(
            r'window\.__APOLLO_STATE__\s*=', webpage, 'apollo state', photo_id, default={})
        client = state.get('defaultClient') or {}
        photo = client.get(f'VisionVideoDetailPhoto:{photo_id}') or next(
            (v for k, v in client.items() if k.startswith('VisionVideoDetailPhoto:')), None)
        if not photo:
            # 电脑网页版经常拒绝访问（页面只返回 {"result":2}）：改用手机分享页，数据是完整的
            return self._from_mobile(photo_id)

        formats = []
        resources = traverse_obj(photo, ('videoResource', 'json', {dict})) or {}
        for codec_key, vcodec in (('h264', 'h264'), ('hevc', 'h265')):
            for rep in traverse_obj(resources, (codec_key, 'adaptationSet', ..., 'representation', ...)):
                rep_url = url_or_none(rep.get('url'))
                if not rep_url:
                    continue
                formats.append({
                    'url': rep_url,
                    'format_id': f'{codec_key}-{rep.get("qualityType") or rep.get("id")}',
                    'format_note': rep.get('qualityLabel'),
                    'ext': 'mp4',
                    'width': int_or_none(rep.get('width')),
                    'height': int_or_none(rep.get('height')),
                    'fps': int_or_none(rep.get('frameRate')),
                    'tbr': int_or_none(rep.get('avgBitrate')),
                    'filesize': int_or_none(rep.get('fileSize')),
                    'vcodec': vcodec,
                    'acodec': 'aac',
                    'http_headers': self._HEADERS,
                })
        if not formats:
            for key, vcodec in (('photoUrl', 'h264'), ('photoH265Url', 'h265')):
                if u := url_or_none(photo.get(key)):
                    formats.append({'url': u, 'format_id': key, 'ext': 'mp4', 'vcodec': vcodec,
                                    'acodec': 'aac', 'http_headers': self._HEADERS})
        if not formats:
            # 没有视频地址：多半是图集作品（电脑网页版不给图片），手机分享页里有
            return self._from_mobile(photo_id)

        author = next((v for k, v in client.items() if k.startswith('VisionVideoDetailAuthor:')), {})
        caption = ' '.join((photo.get('caption') or '').split())
        return {
            'id': photo_id,
            'title': caption or f'快手_{photo_id}',
            'description': caption,
            'uploader': author.get('name'),
            'uploader_id': author.get('id'),
            'duration': (int_or_none(photo.get('duration')) or 0) / 1000 or None,
            'timestamp': (int_or_none(photo.get('timestamp')) or 0) // 1000 or None,
            'thumbnail': url_or_none(photo.get('coverUrl')),
            'like_count': int_or_none(photo.get('realLikeCount')),
            'webpage_url': f'https://www.kuaishou.com/short-video/{photo_id}',
            'formats': formats,
        }


    _MOBILE_HEADERS = {'User-Agent': ANDROID_UA, 'Referer': 'https://m.gifshow.com/'}

    def _from_mobile(self, photo_id):
        webpage = self._download_webpage(f'https://m.gifshow.com/fw/photo/{photo_id}', photo_id,
                                         '下载手机分享页', headers=self._MOBILE_HEADERS)
        state = self._search_json(r'window\.INIT_STATE\s*=', webpage, 'init state', photo_id, default={})
        photo = next((v['photo'] for v in state.values() if isinstance(v, dict)
                      and isinstance(v.get('photo'), dict) and v['photo'].get('photoId')), None)
        if not photo:
            if 'captcha' in webpage.lower():
                raise ExtractorError('快手要求人机验证，请稍后重试', expected=True)
            raise ExtractorError('快手未返回视频数据（可能已删除或设为私密）', expected=True)
        caption = ' '.join((photo.get('caption') or '').split())
        meta = {
            'id': photo_id,
            'title': caption or f'快手_{photo_id}',
            'description': caption,
            'uploader': photo.get('userName'),
            'uploader_id': str(photo.get('userId') or '') or None,
            'timestamp': (int_or_none(photo.get('timestamp')) or 0) // 1000 or None,
            'like_count': int_or_none(photo.get('likeCount')),
            'view_count': int_or_none(photo.get('viewCount')),
            'webpage_url': f'https://www.kuaishou.com/short-video/{photo_id}',
        }
        if photo.get('photoType') not in (None, 'VIDEO'):
            return self._atlas(photo, meta)
        formats = []
        for rep in traverse_obj(photo, ('manifest', 'adaptationSet', ..., 'representation', ...)):
            rep_url = url_or_none(rep.get('url'))
            if not rep_url:
                continue
            codec = {'avc': 'h264', 'hevc': 'h265'}.get(rep.get('videoCodec'), rep.get('videoCodec'))
            formats.append({
                'url': rep_url,
                'format_id': f'{rep.get("videoCodec") or "v"}-{rep.get("qualityType") or rep.get("id")}',
                'format_note': rep.get('qualityLabel'),
                'ext': 'mp4',
                'width': int_or_none(rep.get('width')),
                'height': int_or_none(rep.get('height')),
                'fps': int_or_none(rep.get('frameRate')),
                'tbr': int_or_none(rep.get('avgBitrate')),
                'filesize': int_or_none(rep.get('fileSize')),
                'vcodec': codec,
                'acodec': 'aac',
                'http_headers': self._MOBILE_HEADERS,
            })
        if not formats:
            u = traverse_obj(photo, ('mainMvUrls', 0, 'url', {url_or_none}))
            if u:
                formats.append({'url': u, 'format_id': 'main', 'ext': 'mp4', 'width': int_or_none(photo.get('width')),
                                'height': int_or_none(photo.get('height')), 'acodec': 'aac',
                                'http_headers': self._MOBILE_HEADERS})
        if not formats:
            if self._atlas_data(photo):
                return self._atlas(photo, meta)
            raise ExtractorError('没有找到视频地址', expected=True)
        return {
            **meta,
            'duration': (int_or_none(photo.get('duration')) or 0) / 1000 or None,
            'thumbnail': traverse_obj(photo, ('coverUrls', 0, 'url', {url_or_none})),
            'formats': formats,
        }

    @staticmethod
    def _atlas_data(photo):
        return traverse_obj(photo, (('ext_params', 'extParams', None), 'atlas', {dict}), get_all=False) or {}

    def _atlas(self, photo, meta):
        """快手图集：图片地址 = https://<CDN 域名><路径>（atlas.cdn / cdnList 给域名，atlas.list 给每张图的路径），
        atlas.music 是背景音乐的路径。"""
        atlas = self._atlas_data(photo)
        cdns = [c for c in traverse_obj(atlas, (('cdn', ('cdnList', ..., 'cdn')), ...)) if isinstance(c, str)]
        cdns = list(dict.fromkeys(c.strip('/') for c in cdns if c)) or ['p2.a.yximgs.com']
        sizes = atlas.get('size') or []
        images = []
        for i, path in enumerate(atlas.get('list') or []):
            if not isinstance(path, str) or not path:
                continue
            urls = [path] if path.startswith('http') else [f'https://{c}/{path.lstrip("/")}' for c in cdns]
            size = sizes[i] if i < len(sizes) and isinstance(sizes[i], dict) else {}
            images.append({'url': urls[0], 'alt_urls': urls[1:], 'ext': image_ext(urls[0]),
                           'width': int_or_none(size.get('w')), 'height': int_or_none(size.get('h')),
                           'http_headers': self._MOBILE_HEADERS})
        if not images:
            raise ExtractorError('快手图集里没有找到图片', expected=True)
        music = atlas.get('music')
        music_fmt = None
        if isinstance(music, str) and music:
            murl = music if music.startswith('http') else f'https://{cdns[0]}/{music.lstrip("/")}'
            ext = determine_ext(murl, 'm4a')
            music_fmt = {'format_id': 'music', 'url': murl, 'ext': ext, 'vcodec': 'none',
                         'acodec': 'mp3' if ext == 'mp3' else 'aac', 'format_note': '背景音乐',
                         'http_headers': self._MOBILE_HEADERS}
        return gallery_info({**meta, 'thumbnail': traverse_obj(photo, ('coverUrls', 0, 'url', {url_or_none}))},
                            images, music_fmt)


def _tiktok_images(aweme):
    """TikTok 图集（Photo 模式）的图片：网页数据 imagePost.images[].imageURL.urlList，
    app 接口 image_post_info.images[].display_image.url_list。同一张图有 jpeg / webp / heic 几种地址，jpeg 优先。"""
    out = []
    for path, key in ((('imagePost', 'images'), ('imageURL', 'urlList')),
                      (('image_post_info', 'images'), ('display_image', 'url_list'))):
        for img in traverse_obj(aweme, (*path, ..., {dict})) or []:
            urls = [u for u in traverse_obj(img, (*key, ...)) or [] if url_or_none(u)]
            if not urls:
                continue
            urls.sort(key=lambda u: image_ext(u) != 'jpg')
            out.append({'url': urls[0], 'alt_urls': urls[1:], 'ext': image_ext(urls[0]),
                        'width': int_or_none(img.get('imageWidth') or traverse_obj(img, ('display_image', 'width'))),
                        'height': int_or_none(img.get('imageHeight') or traverse_obj(img, ('display_image', 'height')))})
        if out:
            break
    return out


def _patch_tiktok():
    """TikTok 图集：yt-dlp 只给背景音乐（mp3），这里把图片也取出来做成图文结果（背景音乐还在「仅音频」里）。"""
    from yt_dlp.extractor import tiktok
    base = tiktok.TikTokBaseIE
    for name in ('_parse_aweme_video_web', '_parse_aweme_video_app'):
        orig = getattr(base, name, None)
        if orig is None or getattr(orig, '_vd_patched', False):
            continue

        def make(orig):
            def wrapper(self, aweme_detail, *args, **kwargs):
                info = orig(self, aweme_detail, *args, **kwargs)
                flat = kwargs.get('extract_flat') or (len(args) >= 3 and args[2])
                images = [] if flat else _tiktok_images(aweme_detail)
                if not images:
                    return info
                music = [f for f in info.get('formats') or [] if f.get('vcodec') == 'none']
                fields = {k: v for k, v in info.items() if k not in ('formats', 'thumbnails', 'duration')}
                fields['title'] = ' '.join((aweme_detail.get('desc') or '').split())[:100] or \
                    f'{fields.get("channel") or fields.get("uploader") or "TikTok"} 的图片'
                return gallery_info(fields, images, music)
            wrapper._vd_patched = True
            return wrapper
        setattr(base, name, make(orig))


def _tiktok_photo_ie():
    from yt_dlp.extractor.tiktok import TikTokIE

    class TikTokPhotoIE(TikTokIE):
        """TikTok 图集的链接 tiktok.com/@用户/photo/<id>：yt-dlp 只认 /video/。数据和视频一样取，图片由 _patch_tiktok 处理"""
        IE_NAME = 'tiktok:photo'
        _VALID_URL = r'https?://www\.tiktokv?\.com/@(?P<user_id>[\w\.-]+)?/photo/(?P<id>\d+)'
        _TESTS = []

        @staticmethod
        def _create_url(user_id, video_id):
            return f'https://www.tiktok.com/@{user_id or "_"}/photo/{video_id}'

    return TikTokPhotoIE


class XiaoHongShuNoteIE(InfoExtractor):
    """小红书笔记：图文笔记（yt-dlp 只认视频笔记）和 xhslink.com 分享短链接。视频笔记交回 yt-dlp 的 XiaoHongShu 提取器。

    网页里的 window.__INITIAL_STATE__ → note.noteDetailMap[id].note：type 'normal' 是图文、'video' 是视频。
    图片：imageList[].urlDefault 是网页上显示的压缩图；把其中的图片标识取出来拼成 sns-img-bd.xhscdn.com/<标识> 就是原图。
    实况图：imageList[].livePhoto + stream.h264[0].masterUrl。网页版现在要求链接带 xsec_token（分享链接里有）。"""
    IE_NAME = 'xiaohongshu:note'
    IE_DESC = '小红书'
    _VALID_URL = r'''(?x)https?://(?:
        (?:www\.)?xhslink\.com/(?:[a-z]/)?[\w-]+|
        (?:www\.)?(?:xiaohongshu|rednote)\.com/(?:explore|discovery/item|user/profile/[\da-f]+)/(?P<id>[\da-f]{24})
    )'''
    _HEADERS = {'User-Agent': DESKTOP_UA, 'Referer': 'https://www.xiaohongshu.com/'}

    def _real_extract(self, url):
        note_id = self._match_valid_url(url).group('id')
        if not note_id:
            urlh = self._request_webpage(url, None, '解析短链接', headers=self._HEADERS)
            url = urlh.url
            note_id = self._search_regex(r'/(?:explore|discovery/item|user/profile/[\da-f]+)/([\da-f]{24})',
                                         url, 'note id')
        webpage = self._download_webpage(url, note_id, '下载笔记页', headers=self._HEADERS)
        state = self._search_json(r'window\.__INITIAL_STATE__\s*=', webpage, 'initial state', note_id,
                                  transform_source=js_to_json, default={})
        note = traverse_obj(state, ('note', 'noteDetailMap', note_id, 'note', {dict})) or \
            traverse_obj(state, ('note', 'noteDetailMap', ..., 'note', {dict}), get_all=False) or {}
        if not note:
            if '/login' in url or 'login' in (self._og_search_title(webpage, default='') or '').lower():
                self.raise_login_required('小红书要求登录后才能看这篇笔记')
            raise ExtractorError('小红书没有返回笔记内容：链接要带分享时的 xsec_token（从 App / 网页的「分享」复制完整链接），'
                                 '或者笔记已删除', expected=True)
        user = note.get('user') or {}
        title = ' '.join((note.get('title') or note.get('desc') or '').split())[:100] or f'小红书_{note_id}'
        info = {
            'id': note_id, 'title': title, 'description': note.get('desc'),
            'uploader': user.get('nickname') or user.get('nickName'), 'uploader_id': user.get('userId'),
            'timestamp': (int_or_none(note.get('time')) or 0) // 1000 or None,
            'like_count': int_or_none(traverse_obj(note, ('interactInfo', 'likedCount'))),
            'comment_count': int_or_none(traverse_obj(note, ('interactInfo', 'commentCount'))),
            'tags': traverse_obj(note, ('tagList', ..., 'name', {str})),
            'webpage_url': url,
        }
        if note.get('type') == 'video':
            return {**info, **self._video(note)}
        images = []
        for img in note.get('imageList') or []:
            shown = url_or_none(img.get('urlDefault') or img.get('url')) or \
                traverse_obj(img, ('infoList', ..., 'url', {url_or_none}), get_all=False)
            if not shown:
                continue
            token = '/'.join(shown.split('?')[0].split('/')[5:]).split('!')[0]
            # 原图常常是 HEIC / PNG：要服务器转成原分辨率的 JPEG（imageView2/format/jpg，实测 4936×6581 原样给），
            # 哪儿都能打开；转不了再要原文件，最后才是网页上的压缩图
            urls = ([f'https://sns-img-bd.xhscdn.com/{token}?imageView2/format/jpg',
                     f'https://ci.xiaohongshu.com/{token}?imageView2/format/jpg',
                     f'https://sns-img-bd.xhscdn.com/{token}'] if token else []) + [shown]
            out = {'url': urls[0], 'alt_urls': urls[1:], 'ext': 'jpg' if token else image_ext(shown, 'webp'),
                   'width': int_or_none(img.get('width')), 'height': int_or_none(img.get('height')),
                   'http_headers': self._HEADERS}
            live = traverse_obj(img, ('stream', ('h264', 'h265'), ..., ('masterUrl', ('backupUrls', ...)),
                                      {url_or_none}), get_all=False)
            if img.get('livePhoto') and live:
                out['live'] = {'url': live, 'ext': 'mp4'}
            images.append(out)
        return gallery_info(info, images)

    def _video(self, note):
        """视频笔记（和 yt-dlp 的 XiaoHongShu 提取器取法一样，只是不用再下载一遍网页，标题、作者也齐全）"""
        formats = []
        for codec, streams in (traverse_obj(note, ('video', 'media', 'stream', {dict})) or {}).items():
            for st in streams or []:
                urls = [u for u in [st.get('masterUrl'), *(st.get('backupUrls') or [])] if url_or_none(u)]
                if not urls:
                    continue
                formats.append({
                    'url': urls[0], 'url_candidates': urls if len(urls) > 1 else None,
                    'format_id': f'{codec}-{st.get("qualityType") or st.get("streamType") or len(formats)}',
                    'ext': 'mp4', 'width': int_or_none(st.get('width')), 'height': int_or_none(st.get('height')),
                    'fps': int_or_none(st.get('fps')), 'vcodec': st.get('videoCodec') or codec,
                    'acodec': st.get('audioCodec'), 'tbr': int_or_none(st.get('avgBitrate'), 1000),
                    'filesize': int_or_none(st.get('size')), 'http_headers': self._HEADERS,
                })
        for f in formats:
            if not f.get('url_candidates'):
                f.pop('url_candidates', None)
        if not formats:
            raise ExtractorError('小红书视频笔记里没有找到视频地址', expected=True)
        cover = traverse_obj(note, ('imageList', 0, ('urlDefault', 'url'), {url_or_none}), get_all=False)
        return {'formats': formats, 'thumbnail': cover,
                'duration': int_or_none(traverse_obj(note, ('video', 'capa', 'duration')))}


CUSTOM_EXTRACTORS = (DouyinShareIE, KuaishouShareIE, XiaoHongShuNoteIE)


def register(ydl):
    """把自定义提取器放到 yt-dlp 内置提取器之前（需以 auto_init=False 创建 YoutubeDL）。"""
    _patch_bilibili()
    _patch_twitter()
    _patch_instagram()
    _patch_tiktok()
    from . import fastfd
    fastfd.install()        # 直链格式多连接下载（只在下载任务传了 vd_connections 时生效）
    for ie in (*CUSTOM_EXTRACTORS, _tiktok_photo_ie()):
        ydl.add_info_extractor(ie())
    ydl.add_default_info_extractors()


# ---------------------------------------------------------------- B站 下载节点
#
# B站 给每条视频/音频流一个主地址 + 几个备用地址。主地址大多是 PCDN（借用别人家宽带的 P2P 节点，
# 如 xy*.mcdn.bilivideo.cn:8082、*.mountaintoys.cn:4483），速度很不稳定，有时只有几十 KB/s；
# 备用地址里的官方 CDN（upos-sz-*.bilivideo.com、cn-*.bilivideo.com）通常快十几倍。
# yt-dlp 只用主地址，这里把全部地址收集到 format['url_candidates']，官方节点排前面，
# 下载前再由 fastdl.rank_urls 实测挑最快的。

_PCDN_HOST = re.compile(r'\.mcdn\.bilivideo\.(?:cn|com)$|\.szbdyd\.com$|mountaintoys\.cn$')
# 同一个 upos 地址换成这些官方镜像域名也能下（签名不绑定域名），给测速多几个选择
_BILI_MIRRORS = ('upos-sz-mirrorali.bilivideo.com', 'upos-sz-mirrorhw.bilivideo.com',
                 'upos-sz-mirrorcos.bilivideo.com')


def _is_pcdn(url):
    from urllib.parse import urlparse
    p = urlparse(url)
    return bool(_PCDN_HOST.search(p.hostname or '')) or p.port not in (None, 80, 443)


def bili_url_candidates(base, backups):
    """官方节点（B站 给的备用地址 → 镜像域名）在前，PCDN 节点在后。"""
    from urllib.parse import urlparse
    urls = [u for u in [base, *backups] if u]
    official = [u for u in urls if not _is_pcdn(u)]
    pcdn = [u for u in urls if _is_pcdn(u)]
    src = next((u for u in urls if urlparse(u).path.startswith('/upgcxcode/')), None)
    mirrors = []
    if src:
        p = urlparse(src)
        mirrors = [p._replace(scheme='https', netloc=h).geturl() for h in _BILI_MIRRORS]
    return list(dict.fromkeys(official + mirrors + pcdn))


def _patch_bilibili():
    from yt_dlp.extractor import bilibili as bili
    orig = bili.BilibiliBaseIE.extract_formats
    if getattr(orig, '_vd_patched', False):
        return

    def extract_formats(self, play_info):
        formats = orig(self, play_info)
        backups = {}
        streams = list(traverse_obj(play_info, ('dash', (None, 'dolby'), ('video', 'audio'), ..., {dict})) or [])
        flac = traverse_obj(play_info, ('dash', 'flac', 'audio', {dict}))
        if flac:
            streams.append(flac)
        for s in streams:
            base = traverse_obj(s, 'baseUrl', 'base_url', 'url')
            if base:
                backups[base] = list(traverse_obj(s, 'backupUrl', 'backup_url', default=None) or [])
        for d in play_info.get('durl') or []:
            if d.get('url'):
                backups[d['url']] = list(d.get('backup_url') or [])
        for f in formats:
            if f.get('url') in backups and not f.get('fragments'):
                cands = bili_url_candidates(f['url'], backups[f['url']])
                if len(cands) > 1:
                    f['url_candidates'] = cands
                    f['url'] = cands[0]          # 不测速时也至少避开 PCDN
        return formats

    extract_formats._vd_patched = True
    bili.BilibiliBaseIE.extract_formats = extract_formats


# ---------------------------------------------------------------- X / Instagram 的图片
#
# yt-dlp 只取视频：纯图片的推文报「No video could be found in this tweet」，纯图片的 Instagram 帖子报
# 「No video formats found」，图文混合的只留视频。它其实已经把整条帖子的数据拿到了，这里在它的提取器上打补丁，
# 从同一份数据里把图片也取出来：纯图片 → 一个图文结果；图文混合 → 视频照旧一个视频一个结果，再加一个图文结果。

def _tweet_photos(status):
    """推文里的图片（本身没有就看引用的那条）。原图地址：?format=jpg&name=orig。"""
    for st in (status or {}, (status or {}).get('quoted_status') or {}):
        media = traverse_obj(st, ('extended_entities', 'media', lambda _, m: m['type'] == 'photo', {dict})) or []
        photos = []
        for m in media:
            src = url_or_none(m.get('media_url_https') or m.get('media_url'))
            if not src:
                continue
            ext = image_ext(src)
            base = re.sub(r'\.\w+$', '', src.split('?')[0])
            orig = traverse_obj(m, ('original_info', {dict})) or {}
            photos.append({'url': f'{base}?format={ext}&name=orig', 'ext': ext,
                           'alt_urls': [f'{base}?format={ext}&name=4096x4096', f'{base}?format={ext}&name=large'],
                           'width': int_or_none(orig.get('width')), 'height': int_or_none(orig.get('height'))})
        if photos:
            return photos
    return []


def _tweet_has_video(status):
    media = traverse_obj(status, ((None, 'quoted_status'), 'extended_entities', 'media', ..., 'type')) or []
    return any(t != 'photo' for t in media) or bool((status or {}).get('card'))


def _tweet_gallery(ie, status, twid, photos):
    user = status.get('user') or {}
    text = traverse_obj(status, (('full_text', 'text'), {str}), get_all=False) or ''
    text = re.sub(r'\s*https?://t\.co/\S+', '', text).strip()      # 末尾的 t.co 链接就是图片本身
    title = ' '.join(text.split())[:100] or f'{user.get("name") or "X"} 的图片'
    sn = user.get('screen_name')
    from yt_dlp.utils import unified_timestamp
    info = {
        'id': twid, 'title': title, 'description': text,
        'uploader': user.get('name'), 'uploader_id': sn,
        'channel_id': str(status.get('user_id_str') or user.get('id_str') or '') or None,
        'timestamp': unified_timestamp(status.get('created_at')),
        'like_count': int_or_none(status.get('favorite_count')),
        'repost_count': int_or_none(status.get('retweet_count')),
        'comment_count': int_or_none(status.get('reply_count')),
        'age_limit': 18 if status.get('possibly_sensitive') else 0,
        'webpage_url': f'https://x.com/{sn or "i/web"}/status/{twid}',
    }
    return gallery_info(info, photos)


def _patch_twitter():
    from yt_dlp.extractor import twitter as tw
    ie_cls = tw.TwitterIE
    if getattr(ie_cls._real_extract, '_vd_patched', False):
        return
    orig_status, orig_extract = ie_cls._extract_status, ie_cls._real_extract

    def _extract_status(self, twid):
        # 同一次解析里只取一次（下面先取来看有没有图片，yt-dlp 自己的提取再用这份）
        cache = self.__dict__.setdefault('_vd_status', {})
        if twid not in cache:
            cache[twid] = orig_status(self, twid)
        return cache[twid]

    def _real_extract(self, url):
        self._vd_status = {}
        twid, index = self._match_valid_url(url).group('id', 'index')
        if index and '/photo/' in url:
            url, index = url.split('/photo/')[0], None      # 「…/photo/2」：整条推文的图片都给出来
        status = self._extract_status(twid)
        photos = _tweet_photos(status)
        if photos and not _tweet_has_video(status):
            return _tweet_gallery(self, status, twid, photos)
        result = orig_extract(self, url)
        if not photos or index:
            return result
        gallery = _tweet_gallery(self, status, twid, photos)
        if result.get('_type') == 'playlist':
            result['entries'] = [*result['entries'], gallery]
            return result
        if result.get('_type') in ('url', 'url_transparent'):
            return gallery
        return self.playlist_result([result, gallery], twid, gallery['title'])

    _real_extract._vd_patched = True
    ie_cls._extract_status = _extract_status
    ie_cls._real_extract = _real_extract


def _ig_image(media):
    cand = traverse_obj(media, ('image_versions2', 'candidates', lambda _, v: url_or_none(v['url']), {dict})) or []
    if not cand:
        return None
    best = max(cand, key=lambda c: (c.get('width') or 0) * (c.get('height') or 0))
    return {'url': best['url'], 'ext': image_ext(best['url']),
            'width': int_or_none(best.get('width')), 'height': int_or_none(best.get('height')),
            'alt_urls': [c['url'] for c in cand if c is not best][:2],
            'http_headers': {'Referer': 'https://www.instagram.com/'}}


def _patch_instagram():
    from yt_dlp.extractor import instagram as ig
    base = ig.InstagramBaseIE
    orig = base._extract_product
    if getattr(orig, '_vd_patched', False):
        return

    def _extract_product(self, product_info, video_id=None, get_comments=True):
        info = orig(self, product_info, video_id, get_comments)
        try:
            prod = product_info[0] if isinstance(product_info, list) else product_info
            items = traverse_obj(prod, ('carousel_media', ..., {dict})) or [prod]
            images = [_ig_image(m) for m in items if not m.get('video_versions') and m.get('media_type') != 2]
            images = [x for x in images if x]
            if not images:
                return info
            fields = {k: v for k, v in info.items() if k not in ('_type', 'entries', 'formats', 'thumbnails',
                                                                  'duration', '__post_extractor')}
            fields['title'] = (traverse_obj(prod, ('caption', 'text', {str})) or '').strip()[:100] or \
                f'{fields.get("channel") or "Instagram"} 的图片'
            gallery = gallery_info(fields, images)
            if info.get('_type') == 'playlist':
                videos = [e for e in info.get('entries') or [] if e.get('formats')]
                if not videos:
                    return gallery
                return {**info, 'entries': videos + [gallery]}
            return info if info.get('formats') and len(images) < len(items) else gallery
        except Exception:  # noqa: BLE001 - 取图片出错不影响原来的视频解析
            return info

    _extract_product._vd_patched = True
    base._extract_product = _extract_product
