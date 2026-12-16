#!/usr/bin/env python3
"""Render the Codex quota cache; only CPA contacts the upstream."""
import argparse
import fcntl
import grp
import hashlib
import hmac
import http.client
import json
import math
import os
from pathlib import Path
import secrets
import signal
import stat
import sys
import tempfile
import time

ETC = Path('/etc/cliproxyapi-quota')
WINDOWS = {'five_hour': 18000, 'weekly': 604800}
USAGE = 'https://chatgpt.com/backend-api/wham/usage'
BODY_LIMIT = 4 * 1024 * 1024


class InvalidResponse(Exception):
    pass


class Deadline(Exception):
    pass


def load(path, default=None):
    try:
        with path.open(encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        if default is not None:
            return default
        raise


def protected(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o077:
            raise PermissionError('expected root-only file')
        return f.read(4096).strip()


def write(path, data, gid=None):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
            f.write('\n')
            f.flush()
            if gid is not None:
                os.fchown(f.fileno(), 0, gid)
                os.fchmod(f.fileno(), 0o640)
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def activity(cfg, state, now):
    log = cfg['activity_log']
    old = state.get('offsets', {})
    cursors = {}
    cutoff = now - cfg['idle_window']
    events = [t for t in state.get('events', []) if cutoff <= t <= now]
    previous_latest = max(state.get('events', []), default=0)
    limited = False
    # Tail each retained inode once on discovery; then read only new bytes.
    # A renamed inode can still receive writes before Nginx reopens the log.
    for name in [log + '.' + str(i) for i in range(4, 0, -1)] + [log]:
        try:
            f = open(name, 'rb')
        except FileNotFoundError:
            continue
        with f:
            s = os.fstat(f.fileno())
            key = f'{s.st_dev}:{s.st_ino}'
            if key in cursors:
                continue
            pos = old.get(key, 0)
            if pos > s.st_size:
                pos = 0
            floor = max(0, s.st_size - cfg['log_read_limit'])
            truncated = pos < floor
            limited |= truncated
            f.seek(max(pos, floor))
            data = f.read(s.st_size - f.tell())
            end = data.rfind(b'\n')
            cursors[key] = f.tell() - len(data) + (end + 1)
            if end < 0:
                continue
            lines = data[:end].splitlines()
            if truncated:
                lines = lines[1:]
            for line in lines:
                try:
                    t = float(line)
                except ValueError:
                    continue
                if cutoff <= t <= now:
                    events.append(t)
    events = sorted(events)[-cfg['high_threshold']:]
    state.update(offsets=cursors, events=events)
    if len(events) >= cfg['high_threshold'] and events[0] >= now - cfg['high_window']:
        mode, interval = 'high', cfg['high_interval']
    elif events:
        mode, interval = 'low', cfg['low_interval']
    else:
        mode, interval = 'idle', None
    resumed = bool(events and previous_latest and any(
        t > previous_latest and t - previous_latest >= cfg['idle_window'] for t in events))
    return mode, interval, limited, resumed


def api(cfg, password, path, data=None):
    headers = {'Authorization': 'Bearer ' + password, 'Accept': 'application/json'}
    b = None
    if data is not None:
        b = json.dumps(data).encode()
        headers['Content-Type'] = 'application/json'
    c = http.client.HTTPConnection('127.0.0.1', cfg['cpa_port'], timeout=cfg['network_timeout'])
    try:
        c.request('GET' if b is None else 'POST', '/v0/management/' + path, body=b, headers=headers)
        res = c.getresponse()
        if res.status != 200:
            raise InvalidResponse('management HTTP ' + str(res.status))
        raw = res.read(BODY_LIMIT + 1)
        if len(raw) > BODY_LIMIT:
            raise InvalidResponse('body too large')
        return json.loads(raw)
    finally:
        c.close()


def number(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def get(obj, snake, camel):
    return obj.get(snake, obj.get(camel))


def parse_windows(body, checked):
    result = {}
    if not isinstance(body, dict):
        raise InvalidResponse('upstream shape')
    rl = get(body, 'rate_limit', 'rateLimit')
    if not isinstance(rl, dict):
        raise InvalidResponse('missing rate_limit')
    for slot in (get(rl, 'primary_window', 'primaryWindow'), get(rl, 'secondary_window', 'secondaryWindow')):
        if not isinstance(slot, dict):
            continue
        length = get(slot, 'limit_window_seconds', 'limitWindowSeconds')
        used = get(slot, 'used_percent', 'usedPercent')
        reset = get(slot, 'reset_at', 'resetAt')
        if not number(reset) or reset <= 0:
            delta = get(slot, 'reset_after_seconds', 'resetAfterSeconds')
            reset = checked + delta if number(delta) and delta >= 0 else None
        kind = next((k for k, v in WINDOWS.items() if length == v), None)
        if kind and number(used) and 0 <= used <= 100 and number(reset) and 0 < reset <= 253402300799:
            result[kind] = {'used_percent': used, 'remaining_percent': 100 - used,
                            'reset_at': math.ceil(reset), 'last_success_at': checked}
    if not result:
        raise InvalidResponse('no valid requested window')
    return result


def query(cfg, password, index, account):
    headers = {'Authorization': 'Bearer $TOKEN$', 'Content-Type': 'application/json',
               'User-Agent': 'codex-tui/0.149.1'}
    if account:
        headers['Chatgpt-Account-Id'] = account
    result = api(cfg, password, 'api-call', {'auth_index': index, 'method': 'GET', 'url': USAGE, 'header': headers})
    if not isinstance(result, dict) or result.get('status_code') != 200:
        raise InvalidResponse('upstream HTTP error')
    body = result.get('body')
    return parse_windows(json.loads(body) if isinstance(body, str) else body, int(time.time()))


def fail(cfg, failed, now):
    count = min(failed.get('failures', 0) + 1, 20)
    failed.update(failures=count, retry_at=now + min(cfg['retry_max'], cfg['retry_base'] * 2 ** (count - 1)))


def render(state, now, limited=False):
    rows = []
    for ident, rec in sorted(state.get('accounts', {}).items()):
        windows = {}
        for kind in WINDOWS:
            old = rec.get('windows', {}).get(kind)
            failed = bool(rec.get('failures') or state.get('inventory', {}).get('failures'))
            missing = kind in rec.get('missing', [])
            expired = bool(old and now >= old['reset_at'])
            usable = bool(old and not expired and not missing)
            status = ('cache_expired' if expired else 'window_unavailable' if missing else
                      'query_failed' if failed else 'window_unavailable' if not old else
                      'quota_exhausted' if old['used_percent'] == 100 else 'ok')
            windows[kind] = {'status': status, 'query_failed': failed, 'cache_expired': expired,
                             'used_percent': old['used_percent'] if usable else None,
                             'remaining_percent': old['remaining_percent'] if usable else None,
                             'reset_at': old['reset_at'] if old else None,
                             'last_success_at': old['last_success_at'] if old else None}
        rows.append({'id': ident, 'windows': windows})
    return {'schema_version': 1, 'generated_at': now, 'activity': state['mode'],
            'refresh_interval_seconds': state['interval'], 'activity_log_limited': limited,
            'query_status': state.get('query_status', 'not_queried'), 'accounts': rows}


def due(rec, now, interval, resumed, force, initial):
    if force or initial:
        return True
    if rec.get('retry_at', 0) > now:
        return False
    if interval is None:
        return False
    return resumed or rec.get('attempt_at', 0) + interval <= now or bool(rec.get('failures'))


def run(cfg, state, password, key, now, force, initial, working):
    prev = state.get('mode')
    mode, interval, limited, gap = activity(cfg, state, now)
    state.update(mode=mode, interval=interval)
    accounts = state.setdefault('accounts', {})
    inv = state.setdefault('inventory', {})
    first = initial or not inv.get('attempt_at')
    resumed = mode != 'idle' and (prev == 'idle' or gap)
    pending = any(not a.get('attempt_at') for a in accounts.values())
    poll = (force or first or (pending and inv.get('retry_at', 0) <= now) or (interval is not None and inv.get('retry_at', 0) <= now and
            (resumed or inv.get('failures') or inv.get('attempt_at', 0) + interval <= now or
             any(due(a, now, interval, resumed, False, False) for a in accounts.values()))))
    if not poll:
        return limited
    if not password:
        state['query_status'] = 'credentials_missing'
        return limited
    inv['attempt_at'] = int(now // 300) * 300
    try:
        files = api(cfg, password, 'auth-files').get('files')
        if not isinstance(files, list):
            raise InvalidResponse('invalid account list')
    except (OSError, ValueError, AttributeError, http.client.HTTPException, InvalidResponse) as e:
        fail(cfg, inv, int(time.time()))
        state['query_status'] = 'query_failed'
        print('CPA inventory failed:', str(e) if isinstance(e, InvalidResponse) else type(e).__name__, file=sys.stderr)
        return limited
    inv.update(retry_at=0, failures=0)
    indexed = {}
    for item in files:
        if not isinstance(item, dict) or (item.get('provider') or item.get('type')) != 'codex' or item.get('disabled') is True:
            continue
        idx = item.get('auth_index')
        if not isinstance(idx, str) or not idx:
            continue
        ident = 'acct-' + hmac.new(key, idx.encode(), hashlib.sha256).hexdigest()[:24]
        claims = item.get('id_token')
        account = claims.get('chatgpt_account_id') if isinstance(claims, dict) else None
        indexed[ident] = (idx, account if isinstance(account, str) else None)
    for ident in accounts.keys() - indexed.keys():
        del accounts[ident]
    for ident in indexed:
        accounts.setdefault(ident, {})
    for ident in sorted(indexed, key=lambda i: (accounts[i].get('attempt_at', 0), i)):
        if time.monotonic() + cfg['network_timeout'] + 1 >= working:
            break
        rec = accounts[ident]
        if not due(rec, now, interval, resumed, force, first or not rec.get('attempt_at')):
            continue
        rec['attempt_at'] = int(now // 300) * 300
        try:
            windows = query(cfg, password, *indexed[ident])
            rec.setdefault('windows', {}).update(windows)
            rec.update(retry_at=0, failures=0, missing=list(WINDOWS.keys() - windows.keys()))
        except (OSError, ValueError, OverflowError, http.client.HTTPException, InvalidResponse) as e:
            fail(cfg, rec, int(time.time()))
            print('CPA quota account query failed:', type(e).__name__, file=sys.stderr)
    state['query_status'] = ('no_accounts' if not accounts else
                             'query_failed' if all(x.get('failures') for x in accounts.values()) else
                             'partial' if any(x.get('failures') or x.get('missing') or not x.get('windows') for x in accounts.values()) else 'ok')
    return limited


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--force', action='store_true', help='refresh once even when idle; ignores backoff')
    args = p.parse_args()
    os.umask(0o077)
    cfg = load(ETC / 'config.json')
    root = Path(cfg['state_dir'])
    cache = root / 'public/quota.json'
    with (root / 'private/lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Refresh already running')
            return
        sf = root / 'private/state.json'
        state = load(sf, {})
        key_path = ETC / 'account-hmac-secret'
        if not key_path.exists():
            with key_path.open('xb') as f:
                f.write(secrets.token_hex(32).encode())
        key = protected(key_path)
        try:
            password = protected(ETC / 'credentials').decode('ascii')
        except FileNotFoundError:
            password = ''
        working = time.monotonic() + cfg['run_budget']
        def timeout(*_):
            raise Deadline()
        signal.signal(signal.SIGALRM, timeout)
        signal.setitimer(signal.ITIMER_REAL, cfg['run_budget'])
        try:
            limited = run(cfg, state, password, key, time.time(), args.force, not cache.exists(), working)
        except Deadline:
            limited = False
            state.setdefault('mode', 'unknown')
            state.setdefault('interval', None)
            fail(cfg, state.setdefault('inventory', {}), int(time.time()))
            state['query_status'] = 'query_failed'
            print('Refresh deadline reached', file=sys.stderr)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
        write(sf, state)
        write(cache, render(state, int(time.time()), limited), grp.getgrnam(cfg['nginx_group']).gr_gid)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Bridge failed:', type(exc).__name__, file=sys.stderr)
        sys.exit(1)
