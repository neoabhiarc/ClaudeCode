#!/usr/bin/env python3
"""Rushes, online demo. Sample footage only.

Each visitor connects sample drives and makes their own film drafts. These live in memory and disappear after
two quiet hours or a restart. The code that reads real drives is not part of this demo.
Needs Python 3.9 or newer and nothing else.
"""
import collections
import copy
import json
import os
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get('PORT', '8765'))
SECURE = bool(os.environ.get('RENDER'))
SEED = json.load(open(os.path.join(HERE, 'seed.json'), encoding='utf8'))
PLACES = json.load(open(os.path.join(HERE, 'places.json'), encoding='utf8'))
MAX_VISITORS, QUIET, MAX_BODY = 400, 2 * 3600, 16384
OFF = 'Switched off in this demo. Rushes does this when it runs on your own computer.'

lock = threading.RLock()
visitors = collections.OrderedDict()


def visitor(sid):
    """This visitor's own copy of the sample drives. Nothing is connected until they connect it."""
    now = time.time()
    with lock:
        while visitors and (len(visitors) >= MAX_VISITORS or now - next(iter(visitors.values()))['seen'] > QUIET):
            visitors.popitem(last=False)
        v = visitors.pop(sid, None) or {'trips': copy.deepcopy(SEED['trips']), 'media': copy.deepcopy(SEED['media']), 'added': {},
                                        'films': {}, 'met': now, 'peek': {}, 'scan': None, 'sorted': 0}
        v['seen'] = now
        visitors[sid] = v
        return v


def here(v):
    """The shots this visitor has connected so far."""
    return [m for m in v['media'] if m['top'] in v['added'].get(m['source_id'], ())]


def job(v):
    j = {'running': False, 'phase': '', 'done': 0, 'total': 0, 'label': '', 'error': '', 'queue': 0, 'sorted': v['sorted']}
    s = v['scan']
    if s:
        t = time.time() - s['at']
        if t < 2.2:
            j.update(running=True, phase='look', done=int(s['n'] * min(1, t / 2)), total=s['n'], label=s['label'])
        elif t < 3:
            j.update(running=True, phase='sort', label=s['label'])
        else:
            v['scan'], v['sorted'] = None, v['sorted'] + 1
            j['sorted'] = v['sorted']
    return j


def devices(v):
    out = []
    for s in SEED['sources']:
        known = s['id'] if s['id'] in v['added'] else None
        if s['kind'] == 'drive' and not known and time.time() - v['met'] < 3:
            continue  # it gets "plugged in" a moment after the page opens
        if s['kind'] == 'card' and not v['added']:
            continue
        out.append({'path': s['path'], 'name': s['label'], 'kind': s['kind'], 'size': s['size'], 'known': known, 'quiet': s['kind'] == 'card'})
    return out


def pulse(v):
    return {'devices': devices(v), 'job': job(v), 'render': {'trip': None, 'p': 0, 'busy': False, 'error': ''}}


def film(v, tid):
    t = next((t for t in v['trips'] if t['id'] == tid), None)
    if not t:
        raise ValueError('That trip is no longer here.')
    f = v['films'].get(tid) or {}
    by = {m['id']: m for m in v['media']}
    clips = [{**k, **{x: by[k['m']][x] for x in ('name', 'kind', 'dur', 'w', 'h', 'ts', 'audio', 'source_id', 'city')}, 'online': True} for k in f.get('clips', [])]
    return {'trip': tid, 'title': f.get('title') or t['title'], 'clips': clips, 'tall': bool(f.get('tall')), 'sound': f.get('sound', True),
            'secs': round(sum(k['b'] - k['a'] for k in clips), 2), 'updated': f.get('updated'), 'video': None, 'made': None, 'xml': None}


def state(v):
    ms, sources, trips = here(v), [], []
    for s in SEED['sources']:
        if s['id'] in v['added']:
            mine = [m for m in ms if m['source_id'] == s['id']]
            sources.append({**s, 'files': len(mine), 'videos': sum(m['kind'] == 'video' for m in mine), 'size': sum(m['size'] for m in mine) * 60, 'cloud': 0, 'other': 0})
    for t in sorted(v['trips'], key=lambda t: -t['a']):
        mine = [m for m in ms if m['trip_id'] == t['id']]
        if mine:
            clips = [m for m in mine if m['kind'] == 'video']
            trips.append({**t, 'n': len(mine), 'videos': len(clips), 'secs': sum(m['dur'] for m in clips), 'kept': sum(m['pick'] == 1 for m in mine),
                          'skipped': sum(m['pick'] == -1 for m in mine), 'sources': sorted({m['source_id'] for m in mine}), 'ready': True})
    films = [f for f in (film(v, i) for i in sorted(v['films'], key=lambda i: -v['films'][i]['updated'])) if f['clips']]
    return {'demo': True, 'mac': True, 'sources': sources, 'trips': trips, 'films': films, 'fast': False, 'pulse': pulse(v),
            'homes': [{'name': 'Bengaluru', 'lat': 12.97, 'lon': 77.59}]}


def media_list(v, q):
    trip = int(q['trip']) if q.get('trip', '').isdigit() else None
    out = sorted((m for m in here(v) if trip is None or m['trip_id'] == trip), key=lambda m: m['ts'] if trip else -m['ts'])
    off = int(q['offset']) if q.get('offset', '').isdigit() else 0
    lim = min(int(q['limit']), 1000) if q.get('limit', '').isdigit() else 200
    return {'total': len(out), 'items': [{**m, 'online': True} for m in out[off:off + lim]]}


def places(q):
    q = q.strip().lower()[:60]
    hits = [p for p in PLACES if p[0].lower().startswith(q)][:8] if len(q) > 1 else []
    return [{'name': p[0], 'region': p[3], 'country': p[4], 'lat': p[1], 'lon': p[2]} for p in hits]


def peek(v, path):
    s = next((s for s in SEED['sources'] if s['path'] == path), None)
    if not s:
        raise ValueError('That folder is not there.')
    began = v['peek'].setdefault(s['id'], time.time())
    names = sorted({m['top'] for m in v['media'] if m['source_id'] == s['id']})
    show = min(len(names), int((time.time() - began) / .45))
    folders = []
    for n in names[:show]:
        mine = [m for m in v['media'] if m['source_id'] == s['id'] and m['top'] == n]
        clips = sum(m['kind'] == 'video' for m in mine)
        folders.append({'name': n, 'videos': clips, 'photos': len(mine) - clips, 'size': sum(m['size'] for m in mine)})
    busy = show < len(names)
    return {'path': path, 'name': s['label'], 'busy': busy, 'now': names[show] if busy else '', 'folders': folders,
            'empty': 0 if busy else {1: 3, 2: 0, 3: 3}[s['id']], 'denied': 0}


def number(x, lo, hi):
    x = float(x)
    if not lo <= x <= hi:
        raise ValueError('That cut is outside the shot.')
    return round(x, 3)


def new_clip(m, a=None, b=None):
    end = m['dur'] if m['kind'] == 'video' else 3.0
    a, b = number(a or 0, 0, end), number(end if b is None else b, 0, end if m['kind'] == 'video' else 10)
    if b - a < .3:
        a, b = 0.0, end
    return {'m': m['id'], 'a': a, 'b': b, 'a0': a, 'b0': b}


def post(v, path, b):
    if not isinstance(b, dict):
        raise ValueError('That could not be read.')
    mine = {m['id']: m for m in here(v)}
    if path == '/api/peek':
        return peek(v, b.get('path'))
    if path == '/api/source/add':
        s = next((s for s in SEED['sources'] if s['path'] == b.get('path')), None)
        if not s:
            raise ValueError(OFF)
        names = {m['top'] for m in v['media'] if m['source_id'] == s['id']}
        only = names & set(map(str, b.get('only') or names))
        if not only:
            raise ValueError('Tick at least one folder.')
        v['added'][s['id']] = sorted(set(v['added'].get(s['id'], ())) | only)
        v['scan'] = {'at': time.time(), 'label': s['label'], 'n': sum(m['source_id'] == s['id'] and m['top'] in only for m in v['media'])}
        return {'id': s['id']}
    if path == '/api/source/scan':
        s = next((s for s in SEED['sources'] if s['id'] == b.get('id')), None)
        if s:
            v['scan'] = {'at': time.time(), 'label': s['label'], 'n': sum(m['source_id'] == s['id'] for m in mine.values())}
        return {'ok': True}
    if path == '/api/source/remove':
        v['added'].pop(b.get('id'), None)
        v['peek'].pop(b.get('id'), None)
        return {'ok': True}
    if path == '/api/pick':
        m = mine.get(b.get('id'))
        if not m or b.get('pick') not in (-1, 0, 1):
            raise ValueError('That shot is no longer here.')
        m['pick'] = b['pick']
        f = v['films'].setdefault(m['trip_id'], {'clips': []})
        clips = f['clips']
        i = next((i for i, k in enumerate(clips) if k['m'] == m['id']), None)
        if m['pick'] == 1:
            k = new_clip(m, b.get('a'), b.get('b'))
            if i is not None:
                if b.get('a') is not None:
                    clips[i] = k
            else:
                when = [mine[x['m']]['ts'] if x['m'] in mine else 0 for x in clips]
                clips.insert(next((j for j, w in enumerate(when) if w > m['ts']), len(clips)) if when == sorted(when) else len(clips), k)
        elif i is not None:
            clips.pop(i)
        f['updated'] = time.time()
        return film(v, m['trip_id'])
    if path == '/api/film':
        tid = b.get('trip')
        if not any(t['id'] == tid for t in v['trips']):
            raise ValueError('That trip is no longer here.')
        f = v['films'].setdefault(tid, {'clips': []})
        if 'clips' in b:
            clips = []
            for k in b['clips'][:200]:
                m = mine.get(k.get('m'))
                if m and m['trip_id'] == tid:
                    end = m['dur'] if m['kind'] == 'video' else 10
                    clips.append({'m': m['id'], **{x: number(k[x], 0, end) for x in ('a', 'b', 'a0', 'b0')}})
            f['clips'] = clips
            keep = {k['m'] for k in clips}
            for m in mine.values():
                if m['trip_id'] == tid and m['pick'] == 1 and m['id'] not in keep:
                    m['pick'] = 0
        if isinstance(b.get('title'), str):
            f['title'] = b['title'].strip()[:80]
        for k in ('tall', 'sound'):
            if k in b:
                f[k] = bool(b[k])
        f['updated'] = time.time()
        return film(v, tid)
    if path == '/api/film/xml':
        raise ValueError('The demo stops here. On your own computer this makes a file that opens in DaVinci Resolve or Premiere Pro.')
    if path == '/api/trip':
        t = next((t for t in v['trips'] if t['id'] == b.get('id')), None)
        if t and isinstance(b.get('title'), str):
            t['title'] = b['title'].strip()[:80] or t['title']
        return {'ok': True}
    if path == '/api/trip/place':
        t = next((t for t in v['trips'] if t['id'] == b.get('id')), None)
        p = next((p for p in PLACES if abs(p[1] - float(b['lat'])) < .001 and abs(p[2] - float(b['lon'])) < .001), None)
        if not t or not p:
            raise ValueError('Pick a place from the list.')
        t.update(kind='trip', title=p[0], city=p[0], region=p[3], country=p[4], cc=p[5], lat=p[1], lon=p[2])
        for m in v['media']:
            if m['trip_id'] == t['id']:
                m.update(city=p[0], region=p[3], lat=p[1], lon=p[2])
        return {'trip': t['id']}
    raise ValueError(OFF)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = 30
    server_version, sys_version = 'Rushes', ''

    def log_message(self, *a):
        pass

    def session(self):
        m = re.search(r'(?:^|;\s*)rushes=([A-Za-z0-9_-]{32})(?:;|$)', self.headers.get('Cookie') or '')
        self.sid = m.group(1) if m else secrets.token_urlsafe(24)
        self.fresh = not m
        return visitor(self.sid)

    def send(self, code, body, ctype='application/json; charset=utf-8', extra=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        head = {'Content-Type': ctype, 'Content-Length': str(len(body)), 'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
                'Referrer-Policy': 'no-referrer', 'X-Robots-Tag': 'noindex, nofollow', 'Cache-Control': 'no-store',
                'Content-Security-Policy': "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                           "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"}
        head.update(extra or {})
        if getattr(self, 'fresh', False):
            head['Set-Cookie'] = 'rushes=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d%s' % (self.sid, QUIET, '; Secure' if SECURE else '')
        for k, val in head.items():
            self.send_header(k, val)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_GET(self):
        self.fresh = False
        u = urlparse(self.path)
        q = {k: x[0] for k, x in parse_qs(u.query).items()}
        try:
            if u.path == '/healthz':
                return self.send(200, {'ok': True}, extra={'Access-Control-Allow-Origin': '*'})
            if u.path == '/robots.txt':
                return self.send(200, b'User-agent: *\nDisallow: /\n', 'text/plain')
            if u.path == '/':
                return self.file('static/index.html', 'no-cache')
            if u.path == '/credits':
                return self.file('CREDITS.md', 'no-cache')
            if u.path.startswith('/static/'):
                return self.file('static/' + os.path.basename(unquote(u.path)))
            if u.path == '/api/state':
                return self.send(200, state(self.session()))
            if u.path == '/api/pulse':
                return self.send(200, pulse(self.session()))
            if u.path == '/api/film':
                return self.send(200, film(self.session(), int(q['trip']) if q.get('trip', '').isdigit() else 0))
            if u.path == '/api/media':
                return self.send(200, media_list(self.session(), q))
            if u.path == '/api/places':
                return self.send(200, places(q.get('q', '')))
            m = re.match(r'/(thumb|view|file)/(\d{1,4})$', u.path)
            if m:
                return self.file('media/%s/%s.%s' % (m.group(1), m.group(2), 'mp4' if m.group(1) == 'file' else 'jpg'))
            self.send(404, {'error': 'Not found'})
        except ValueError as e:
            self.send(404, {'error': str(e)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    do_HEAD = do_GET

    def do_POST(self):
        self.fresh = False
        size = self.headers.get('Content-Length') or '0'
        if not size.isdigit() or int(size) > MAX_BODY or self.headers.get('X-Rushes') != '1':
            self.close_connection = True
            return self.send(403, {'error': OFF})
        raw = self.rfile.read(int(size))
        try:
            b = json.loads(raw or b'{}')
            if not isinstance(b, dict):
                raise ValueError('That request was not understood.')
            v = self.session()
            with lock:
                r = post(v, urlparse(self.path).path, b)
            self.send(200, r)
        except json.JSONDecodeError:
            self.send(400, {'error': 'That request was not understood.'})
        except (ValueError, KeyError, TypeError) as e:
            self.send(400, {'error': str(e) if type(e) is ValueError else 'That request was missing something.'})

    def file(self, name, cache='public, max-age=86400'):
        p = os.path.join(HERE, name)
        if not os.path.isfile(p):
            return self.send(404, {'error': 'Not found'})
        ctype = {'.html': 'text/html; charset=utf-8', '.woff2': 'font/woff2', '.json': 'application/json', '.jpg': 'image/jpeg',
                 '.mp4': 'video/mp4'}.get(os.path.splitext(p)[1], 'text/plain; charset=utf-8')
        size = os.path.getsize(p)
        r = re.match(r'bytes=(\d*)-(\d*)$', self.headers.get('Range') or '')
        with open(p, 'rb') as f:
            if not r or not (r.group(1) or r.group(2)):
                return self.send(200, f.read(), ctype, {'Cache-Control': cache, 'Accept-Ranges': 'bytes'})
            if r.group(1):
                a, b = int(r.group(1)), min(int(r.group(2) or size - 1), size - 1)
            else:
                a, b = max(0, size - int(r.group(2))), size - 1
            if a > b:
                return self.send(416, b'', ctype, {'Content-Range': 'bytes */%d' % size})
            f.seek(a)
            self.send(206, f.read(b - a + 1), ctype, {'Cache-Control': cache, 'Accept-Ranges': 'bytes', 'Content-Range': 'bytes %d-%d/%d' % (a, b, size)})


class Quiet(ThreadingHTTPServer):
    def handle_error(self, request, address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, address)


if __name__ == '__main__':
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.request_queue_size = 64
    print('Rushes demo on port %d' % PORT, flush=True)
    Quiet(('0.0.0.0', PORT), Handler).serve_forever()
