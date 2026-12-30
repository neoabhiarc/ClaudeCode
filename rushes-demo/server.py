#!/usr/bin/env python3
"""Rushes, online demo. Sample footage only.

Each visitor gets their own stars, notes and progress. These live in memory and disappear after
two quiet hours or a restart. The code that reads real drives is not part of this demo.
Needs Python 3.9 or newer and nothing else.
"""
import collections
import copy
import json
import os
import re
import secrets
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

STEPS = [
    {'t': 'Watch ten clips', 'd': 'Star any shot that makes you feel something. No sorting yet.', 'm': 10},
    {'t': 'Reach twenty stars', 'd': 'Twenty shots are enough for a one minute film.', 'm': 15},
    {'t': 'Write one line', 'd': 'What is this film about? Put it in the notes.', 'm': 5},
    {'t': 'Choose the music', 'd': 'One track. The first one you like twice.', 'm': 15},
    {'t': 'Send stars to your editor', 'd': 'Use the timeline button, then import that file.', 'm': 5},
    {'t': 'Cut the first fifteen seconds', 'd': 'Only the opening. Stop there if you want to.', 'm': 30},
    {'t': 'Finish the rough cut', 'd': 'Ugly is fine. It has to reach the last shot.', 'm': 90},
    {'t': 'Export and share it', 'd': 'Send it to one person who was there.', 'm': 30},
]

lock = threading.RLock()
visitors = collections.OrderedDict()


def visitor(sid):
    """This visitor's own copy of the sample index."""
    now = time.time()
    with lock:
        while visitors and (len(visitors) >= MAX_VISITORS or now - next(iter(visitors.values()))['seen'] > QUIET):
            visitors.popitem(last=False)
        v = visitors.pop(sid, None) or {'trips': copy.deepcopy(SEED['trips']), 'media': copy.deepcopy(SEED['media'])}
        v['seen'] = now
        visitors[sid] = v
        return v


def state(v):
    online = {s['id'] for s in SEED['sources'] if s['online']}
    sources = []
    for s in SEED['sources']:
        ms = [m for m in v['media'] if m['source_id'] == s['id']]
        sources.append({**s, 'files': len(ms), 'videos': sum(m['kind'] == 'video' for m in ms), 'size': sum(m['size'] for m in ms), 'cloud': 0})
    trips = []
    for t in sorted(v['trips'], key=lambda t: -t['a']):
        ms = [m for m in v['media'] if m['trip_id'] == t['id']]
        clips = [m for m in ms if m['kind'] == 'video']
        src = sorted({m['source_id'] for m in ms})
        trips.append({**t, 'n': len(ms), 'videos': len(clips), 'secs': sum(m['dur'] for m in clips),
                      'stars': sum(m['star'] for m in ms), 'sources': src, 'ready': bool(set(src) & online)})
    return {'sources': sources, 'trips': trips, 'projects': SEED['projects'], 'steps': STEPS, 'setup': True, 'mac': False,
            'job': {'running': False, 'phase': '', 'done': 0, 'total': 0, 'label': '', 'error': '', 'queue': 0},
            'homes': [{'name': 'Bengaluru', 'lat': 12.97, 'lon': 77.59}], 'dup': {'s': 0, 'n': 0},
            'timeline': {'n': 0, 'a': None, 'b': None}, 'videoPreviews': True, 'volumes': []}


def media_list(v, q):
    trip = int(q['trip']) if q.get('trip', '').isdigit() else None
    online = {s['id']: s['online'] for s in SEED['sources']}
    out = [m for m in v['media'] if (trip is None or m['trip_id'] == trip)
           and (q.get('kind') != 'video' or m['kind'] == 'video') and (q.get('kind') != 'photo' or m['kind'] != 'video')
           and (not q.get('star') or m['star'])]
    out.sort(key=lambda m: m['ts'] if trip else -m['ts'])
    off = int(q['offset']) if q.get('offset', '').isdigit() else 0
    return {'total': len(out), 'items': [{**m, 'online': online[m['source_id']]} for m in out[off:off + 200]]}


def places(q):
    q = q.strip().lower()[:60]
    hits = [p for p in PLACES if p[0].lower().startswith(q)][:8] if len(q) > 1 else []
    return [{'name': p[0], 'region': p[3], 'country': p[4], 'lat': p[1], 'lon': p[2]} for p in hits]


def post(v, path, b):
    trip = next((t for t in v['trips'] if t['id'] == b.get('id')), None)
    if path == '/api/star':
        m = next((m for m in v['media'] if m['id'] == b.get('id')), None)
        if not m:
            raise ValueError('That shot is no longer here.')
        m['star'] = 1 if b.get('star') else 0
        return {'ok': True}
    if path == '/api/trip':
        if not trip:
            raise ValueError('That trip is no longer here.')
        if b.get('status') == 'editing':
            other = next((t for t in v['trips'] if t['status'] == 'editing' and t is not trip), None)
            if other and not b.get('force'):
                return {'conflict': other['title']}
            if other:
                other['status'] = 'waiting'
        if b.get('status') in ('waiting', 'editing', 'done', 'skip'):
            trip['status'] = b['status']
        if isinstance(b.get('step'), int):
            trip['step'] = max(0, min(len(STEPS), b['step']))
        if isinstance(b.get('title'), str):
            trip['title'] = b['title'].strip()[:80] or trip['title']
        if isinstance(b.get('notes'), str):
            trip['notes'] = b['notes'][:2000]
        if any(m['id'] == b.get('cover') and m['trip_id'] == trip['id'] for m in v['media']):
            trip['cover'] = b['cover']
        return {'ok': True}
    if path == '/api/trip/place':
        p = next((p for p in PLACES if abs(p[1] - float(b['lat'])) < .001 and abs(p[2] - float(b['lon'])) < .001), None)
        if not trip or not p:
            raise ValueError('Pick a place from the list.')
        trip.update(kind='trip', title=p[0], city=p[0], region=p[3], country=p[4], cc=p[5], lat=p[1], lon=p[2])
        for m in v['media']:
            if m['trip_id'] == trip['id']:
                m.update(city=p[0], region=p[3], lat=p[1], lon=p[2])
        return {'trip': trip['id']}
    if path == '/api/export':
        n = sum(m['star'] for m in v['media'] if trip and m['trip_id'] == trip['id'])
        if not n:
            raise ValueError('Star some shots first. Starred shots become the timeline.')
        return {'count': n}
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
            if u.path == '/api/media':
                return self.send(200, media_list(self.session(), q))
            if u.path == '/api/job':
                return self.send(200, state({'trips': [], 'media': []})['job'])
            if u.path == '/api/places':
                return self.send(200, places(q.get('q', '')))
            m = re.match(r'/(thumb|view|file)/(\d{1,4})$', u.path)
            if m:
                return self.file('media/%s/%s.%s' % (m.group(1), m.group(2), 'mp4' if m.group(1) == 'file' else 'jpg'))
            self.send(404, {'error': 'Not found'})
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


if __name__ == '__main__':
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.request_queue_size = 64
    print('Rushes demo on port %d' % PORT, flush=True)
    ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()
