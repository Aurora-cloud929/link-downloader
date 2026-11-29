"""（开发用，测试 Telegram 功能）直接和 pan-engine 说话（不开界面）：按顺序发一串请求，打印回复和事件。

用法：python tg_rpc.py <沙盒目录> <请求列表 JSON 文件> [--quiet-events]
请求列表：[["方法", {参数}, 超时秒数(可选)], ...]；参数里的字符串 "$sid" 会换成上一次 tgOpen 返回的 sessionId，
"$first:N" 会换成上一次扫描结果里前 N 个文件的 ID 列表，"$smallest:N" 换成最小的 N 个。
"""
import json
import os
import subprocess
import sys
import threading
import time

box = os.path.abspath(sys.argv[1])
reqs = json.load(open(sys.argv[2], encoding='utf-8'))
quiet = '--quiet-events' in sys.argv
data = os.path.join(box, 'VideoDownloader', 'pan')
dl = os.path.join(box, 'dl')
os.makedirs(data, exist_ok=True)
os.makedirs(dl, exist_ok=True)
exe = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'pan', 'bin', 'pan-engine.exe')
p = subprocess.Popen([exe, '-data', data, '-download', dl, '-app-version', '2.6.0'], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
replies = {}
cond = threading.Condition()
log_lines = []


def reader():
    for line in p.stdout:
        msg = json.loads(line)
        if msg.get('id'):
            with cond:
                replies[msg['id']] = msg
                cond.notify_all()
        elif not quiet or msg.get('event') in ('fatal',):
            ev = msg.get('event')
            d = msg.get('data')
            if ev == 'progress':
                items = (d or {}).get('items') or []
                print(f'  [progress] speed={(d or {}).get("totalSpeed", 0) / 1e6:.2f} MB/s ' +
                      ' '.join(f'{i["downloaded"] / 1e6:.1f}/{i["size"] / 1e6:.1f}MB c{i.get("conns")}' for i in items[:4]),
                      flush=True)
            elif ev == 'tasks':
                for t in (d or {}).get('updated') or []:
                    print(f'  [task] {t["status"]} {t["name"][:50]} {t.get("error") or t.get("phase") or ""}', flush=True)
            elif ev != 'ready':
                print(f'  [{ev}] {json.dumps(d, ensure_ascii=False)[:200]}', flush=True)


def errreader():
    for line in p.stderr:
        log_lines.append(line.decode('utf-8', 'replace').rstrip())


threading.Thread(target=reader, daemon=True).start()
threading.Thread(target=errreader, daemon=True).start()
nid = [0]
last = {}


def call(method, params, timeout=60):
    nid[0] += 1
    rid = nid[0]
    p.stdin.write((json.dumps({'id': rid, 'method': method, 'params': params}, ensure_ascii=False) + '\n').encode())
    p.stdin.flush()
    end = time.time() + timeout
    with cond:
        while rid not in replies:
            left = end - time.time()
            if left <= 0:
                return {'error': f'超时（{timeout}s）'}
            cond.wait(left)
        return replies.pop(rid)


def subst(v):
    if isinstance(v, str):
        if v == '$sid':
            return last.get('sid', '')
        if v.startswith('$first:'):
            return [it['id'] for it in last.get('items', [])[:int(v[7:])]]
        if v.startswith('$private:'):
            ds = [d for d in last.get('dialogs', []) if not d.get('username') and d.get('kind') != 'chat']
            n = int(v[9:])
            return ds[n]['url'] if len(ds) > n else ''
        if v.startswith('$sized:'):
            lo, hi = (float(x) * 1e6 for x in v[7:].split(':'))
            return [it['id'] for it in last.get('items', []) if lo <= (it.get('size') or 0) <= hi][:1]
        if v.startswith('$smallest:'):
            items = sorted(last.get('items', []), key=lambda it: it.get('size') or 0)
            return [it['id'] for it in items[:int(v[10:])]]
        return v
    if isinstance(v, dict):
        return {k: subst(x) for k, x in v.items()}
    if isinstance(v, list):
        return [subst(x) for x in v]
    return v


def show(method, res):
    if res.get('error'):
        print(f'{method} -> ERROR {res["error"]}', flush=True)
        return
    r = res.get('result')
    if method == 'tgOpen' and r:
        last['sid'] = r.get('sessionId')
        brief = {k: r.get(k) for k in ('title', 'kind', 'username', 'members', 'counts', 'post', 'postError', 'noforwards')}
        brief['avatar'] = bool(r.get('avatar'))
        brief['postItems'] = [{k: it.get(k) for k in ('id', 'kind', 'size', 'duration', 'width', 'height', 'mime')}
                              for it in r.get('postItems') or []]
        if r.get('postItems'):
            last['items'] = r['postItems']
        print(f'{method} -> {json.dumps(brief, ensure_ascii=False)}', flush=True)
    elif method == 'tgScan' and r:
        items = r.get('items') or []
        last['items'] = items
        kinds = {}
        for it in items:
            kinds[it['kind']] = kinds.get(it['kind'], 0) + 1
        sizes = sorted(it.get('size') or 0 for it in items)
        print(f'{method} -> {len(items)} 个, loaded={r.get("loaded")} total={r.get("total")} done={r.get("done")} '
              f'kinds={kinds} thumbs={sum(1 for it in items if it.get("thumb"))} '
              f'size min={sizes[0] / 1e6 if sizes else 0:.1f}MB max={sizes[-1] / 1e6 if sizes else 0:.1f}MB', flush=True)
        big = sorted(items, key=lambda it: it.get('size') or 0, reverse=True)[:3]
        print('   largest:', ', '.join(f"{it['id']}={(it.get('size') or 0) / 1e6:.1f}MB" for it in big), flush=True)
        for it in items[:3]:
            print(f'   e.g. id={it["id"]} kind={it["kind"]} dur={it.get("duration")} {it.get("width")}x{it.get("height")} '
                  f'size={(it.get("size") or 0) / 1e6:.1f}MB name.ext={os.path.splitext(it.get("name", ""))[1]}', flush=True)
    elif method == 'tgDialogs' and isinstance(r, list):
        last['dialogs'] = r
        kinds = {}
        for d in r:
            kinds[d['kind']] = kinds.get(d['kind'], 0) + 1
        print(f'{method} -> {len(r)} 个 {kinds} 私有={sum(1 for d in r if not d.get("username"))}', flush=True)
    elif method in ('tgLoginQR', 'tgLoginState') and r:
        print(f'{method} -> stage={r.get("stage")} qr={bool(r.get("qr"))} expiresIn={r.get("expiresIn")} '
              f'error={r.get("error", "")}', flush=True)
    elif method == 'debugStacks' and r:
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'stacks.txt')
        open(out, 'w', encoding='utf-8').write(r)
        print(f'{method} -> {len(r)} bytes -> {out}', flush=True)
    elif method == 'tgStatus':
        print(f'{method} -> {json.dumps(r, ensure_ascii=False)}', flush=True)
    else:
        print(f'{method} -> {json.dumps(r, ensure_ascii=False)[:600]}', flush=True)


for item in reqs:
    method, params = item[0], subst(item[1] if len(item) > 1 else {})
    timeout = item[2] if len(item) > 2 else 60
    if method == 'sleep':
        time.sleep(params)
        continue
    if method == 'waitTasks':           # 等所有任务结束：{"timeout": 秒}
        t0 = time.time()
        while time.time() - t0 < params.get('timeout', 600):
            r = call('listTasks', {}, 10).get('result') or []
            if r and all(t['status'] in ('completed', 'failed', 'paused') for t in r):
                break
            time.sleep(2)
        for t in call('listTasks', {}, 10).get('result') or []:
            took = (t.get('finishedAt', 0) - t.get('createdAt', 0)) / 1000
            mb = (t.get('size') or 0) / 1e6
            print(f'TASK {t["status"]} size={mb:.1f}MB took={took:.1f}s avg={mb / took if took > 0 else 0:.2f}MB/s '
                  f'path={t.get("filePath", "")[-60:]} err={t.get("error", "")}', flush=True)
        continue
    t0 = time.time()
    res = call(method, params, timeout)
    print(f'  ({time.time() - t0:.1f}s)', end=' ', flush=True)
    show(method, res)

call('shutdown', {}, 10)
time.sleep(0.5)
print('--- 引擎日志（最后 25 行）---')
for line in log_lines[-25:]:
    print(line)
