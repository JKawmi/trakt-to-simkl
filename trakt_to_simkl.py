#!/usr/bin/env python3
"""Move a Trakt data export (ZIP) to Simkl.

  login                 connect your Simkl account
  dry-run EXPORT.zip    show what would be sent, without contacting Simkl
  test EXPORT.zip       send a few titles first
  import EXPORT.zip     send everything, then verify it
  verify EXPORT.zip     compare Simkl with the export (read-only)
  changes               show what changed in Simkl since the last run (read-only)
  logout                revoke access and delete the saved login
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

API = 'https://api.simkl.com'
APP, VERSION = 'trakt-to-simkl', '1.0'
CONFIG = os.path.expanduser('~/.config/trakt-to-simkl')
LISTS = ('movies', 'shows', 'anime')


# --- storage -----------------------------------------------------------------

def path(name):
    return os.path.join(CONFIG, name)


def save(name, data):
    """Write a file that only the current user can read."""
    os.makedirs(CONFIG, mode=0o700, exist_ok=True)
    fd = os.open(path(name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(data, f)


def read(name):
    try:
        with open(path(name)) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def client_id():
    value = os.environ.get('SIMKL_CLIENT_ID') or (read('config.json') or {}).get('client_id')
    if not value:
        sys.exit('No client_id found. Run: login')
    return value


def token():
    saved = read('token.json')
    if not saved:
        print('Not logged in to Simkl yet.')
        login()
        saved = read('token.json')
    return saved['access_token']


# --- Simkl API ---------------------------------------------------------------

def http(method, endpoint, params=None, body=None, form=None, auth=None):
    url, headers, data = API + endpoint, {'User-Agent': f'{APP}/{VERSION}'}, None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    else:
        url += '?' + urllib.parse.urlencode({'client_id': client_id(), 'app-name': APP, 'app-version': VERSION, **(params or {})})
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    if auth:
        headers['Authorization'] = 'Bearer ' + auth
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=120) as r:
            status, text = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read()
        if status == 401 and auth:
            sys.exit('Simkl says the login is no longer valid. Run: login')
    except urllib.error.URLError as e:
        sys.exit(f'Could not reach Simkl: {e.reason}')
    try:
        return status, json.loads(text) if text else {}
    except ValueError:
        return status, {'raw': text[:300].decode('utf-8', 'replace')}


def login():
    cid = os.environ.get('SIMKL_CLIENT_ID') or input('Simkl client_id: ').strip()
    if not cid:
        sys.exit('No client_id entered.')
    status, r = http('POST', '/oauth2/device', form={'client_id': cid, 'scope': 'media:read media:write'})
    if status != 200:
        sys.exit(f'Login could not start: {status} {r}')
    print('Open this link and click Allow:\n ', r['verification_uri_complete'], flush=True)
    end, wait = time.time() + r['expires_in'], r.get('interval', 5)
    while time.time() < end:
        time.sleep(wait)
        status, t = http('POST', '/oauth2/token', form={
            'grant_type': 'urn:ietf:params:oauth:grant-type:device_code',
            'client_id': cid, 'device_code': r['device_code']})
        if status == 200:
            save('config.json', {'client_id': cid})
            save('token.json', t)
            print('Connected.')
            if 'media:write' not in t.get('scope', ''):
                print('Warning: this login is read-only, so importing will fail.')
            return
        if t.get('error') == 'slow_down':
            wait += 5
        elif t.get('error') != 'authorization_pending':
            sys.exit(f"Login failed: {status} {t.get('error')}")
    sys.exit('The login link expired. Run login again.')


def logout():
    if not read('token.json'):
        sys.exit('Not logged in.')
    status, _ = http('POST', '/oauth2/revoke', form={'client_id': client_id(), 'token': token()})
    if status != 200:
        sys.exit(f'Simkl did not confirm ({status}). The saved login was kept.')
    os.remove(path('token.json'))
    print('Access revoked and saved login deleted.')


def library():
    """Return the whole Simkl library as {'movies': [...], 'shows': [...], 'anime': [...]}."""
    auth, full = token(), {'extended': 'full', 'episode_watched_at': 'yes', 'include_all_episodes': 'original'}

    def get(kind):
        return http('GET', '/sync/all-items/' + kind, {'extended': 'full'} if kind == 'movies' else full, auth=auth)
    with ThreadPoolExecutor(3) as pool:
        results = dict(zip(LISTS, pool.map(get, LISTS)))
    for kind, (status, r) in results.items():
        if status != 200:
            sys.exit(f'Could not read {kind}: {status} {json.dumps(r)[:300]}')
    return {kind: (r or {}).get(kind) or [] for kind, (_, r) in results.items()}


# --- Trakt export ------------------------------------------------------------

def load(zip_path):
    """Read the export and return (movies, shows, watchlist) in Simkl's format."""
    try:
        z = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile) as e:
        sys.exit(f'Could not open the export: {e}')
    names = z.namelist()

    def get(name):
        return json.loads(z.read(name)) if name in names else []
    history = [h for n in names if re.fullmatch(r'watched-history-\d+\.json', n) for h in get(n)]
    if not history:
        sys.exit('No watched-history files found. Is this a Trakt export?')
    ratings = {(t, x[t]['ids']['trakt']): x['rating'] for t in ('movie', 'show') for x in get(f'ratings-{t}s.json')}
    movies, episodes, shows, seen = {}, defaultdict(dict), {}, set()
    for h in history:  # keep the latest watch date of each movie and episode
        when = h['watched_at']
        if h['type'] == 'movie':
            key = h['movie']['ids']['trakt']
            if key not in movies or when > movies[key][0]:
                movies[key] = (when, h['movie'])
        elif h['type'] == 'episode':
            key, ep = h['show']['ids']['trakt'], (h['episode']['season'], h['episode']['number'])
            shows[key] = h['show']
            episodes[key][ep] = max(episodes[key].get(ep, ''), when)

    def base(kind, key, o):
        seen.add((kind, key))
        d = {'title': o['title'], 'year': o['year'], 'ids': {k: o['ids'][k] for k in ('imdb', 'tmdb', 'tvdb') if o['ids'].get(k)}}
        if (kind, key) in ratings:
            d['rating'] = ratings[kind, key]
        return d
    out_movies = [{**base('movie', k, o), 'watched_at': when} for k, (when, o) in movies.items()]
    out_shows = []
    for key, eps in episodes.items():
        seasons = defaultdict(list)
        for (s, n), when in sorted(eps.items()):
            seasons[s].append({'number': n, 'watched_at': when})
        out_shows.append({**base('show', key, shows[key]), 'use_tmdb_seasons': True,
                          'seasons': [{'number': s, 'episodes': e} for s, e in seasons.items()]})
    watchlist = {'movies': [], 'shows': []}
    for x in get('lists-watchlist.json'):
        kind = x['type']
        if kind in ('movie', 'show') and (kind, x[kind]['ids']['trakt']) not in seen:
            watchlist[kind + 's'].append({'to': 'plantowatch', **base(kind, x[kind]['ids']['trakt'], x[kind])})
    return out_movies, out_shows, watchlist


def count(show):
    return sum(len(s['episodes']) for s in show['seasons'])


def batches(movies, shows, watchlist):
    out = [('/sync/history', {'movies': movies[i:i + 50]}) for i in range(0, len(movies), 50)]
    group, n = [], 0
    for show in shows:  # a show is never split across requests
        if group and (n + count(show) > 200 or len(group) >= 50):
            out.append(('/sync/history', {'shows': group}))
            group, n = [], 0
        group.append(show)
        n += count(show)
    if group:
        out.append(('/sync/history', {'shows': group}))
    planned = {k: v for k, v in watchlist.items() if v}
    if planned:
        out.append(('/sync/add-to-list', planned))
    return out


# --- commands ----------------------------------------------------------------

def send(todo):
    auth, missing = token(), []
    for i, (endpoint, body) in enumerate(todo, 1):
        for _ in range(4):
            status, r = http('POST', endpoint, body=body, auth=auth)
            if status == 400 and r.get('error') == 'RATE_LIMIT':  # Simkl's 20-second write lock
                time.sleep(25)
                continue
            break
        if status not in (200, 201):
            sys.exit(f'Stopped at request {i} of {len(todo)}: {status} {json.dumps(r)[:500]}')
        missing += [x.get('title') or str(x) for v in r.get('not_found', {}).values() for x in v]
        print(f'  {i}/{len(todo)} sent', flush=True)
        if i < len(todo):
            time.sleep(3)
    print('Not found on Simkl:', ', '.join(missing) if missing else 'none')


def run_import(cmd, zip_path):
    movies, shows, watchlist = load(zip_path)
    if cmd == 'test':
        movies, shows = movies[:1], sorted(shows, key=count)[:2]
        watchlist = {k: v[:1] for k, v in watchlist.items()}
    todo = batches(movies, shows, watchlist)
    print(f"{len(movies)} movies, {sum(map(count, shows))} episodes from {len(shows)} shows, "
          f"{sum(map(len, watchlist.values()))} plan to watch, in {len(todo)} requests")
    if cmd == 'dry-run':
        return
    for x in movies + shows + watchlist['movies'] + watchlist['shows'] if cmd == 'test' else []:
        print('  ', x['title'], f"({x['year']})")
    token()  # log in first if needed
    if input('Type yes to add these to your Simkl account: ').strip().lower() != 'yes':
        sys.exit('Cancelled, nothing sent.')
    send(todo)
    if cmd == 'import':
        print('Checking Simkl against the export...')
        verify(zip_path)


def media(entry):
    return entry.get('movie') or entry.get('show') or entry.get('anime')


def watched(entry):
    return {(s['number'], e['number']): e['watched_at'] for s in entry.get('seasons') or [] for e in s['episodes'] if e.get('watched_at')}


def verify(zip_path):
    movies, shows, watchlist = load(zip_path)
    lib, index, problems = library(), {}, 0
    for kind in LISTS:
        for x in lib[kind]:
            for k in ('imdb', 'tmdb', 'tvdb'):
                if media(x)['ids'].get(k):
                    index.setdefault(('movie' if 'movie' in x else 'show', k, str(media(x)['ids'][k])), x)

    def find(kind, item):
        return next((index[kind, k, str(v)] for k, v in item['ids'].items() if (kind, k, str(v)) in index), None)

    def same(a, b):
        return bool(a and b) and abs(datetime.fromisoformat(a.replace('Z', '+00:00')).timestamp()
                                     - datetime.fromisoformat(b.replace('Z', '+00:00')).timestamp()) <= 60

    def report(title, text):
        nonlocal problems
        problems += 1
        print(f'  {title}: {text}')
    for m in movies:
        x = find('movie', m) or find('show', m)
        if not x:
            report(m['title'], 'missing')
        elif x['status'] != 'completed':
            report(m['title'], f"is \"{x['status']}\", not completed")
        elif not same(m['watched_at'], x.get('last_watched_at')):
            report(m['title'], 'different watch date')
    for s in shows:
        x = find('show', s) or find('movie', s)
        if not x:
            report(s['title'], 'missing')
            continue
        want, have = {(q['number'], e['number']): e['watched_at'] for q in s['seasons'] for e in q['episodes']}, watched(x)
        lost, extra = sorted(set(want) - set(have)), sorted(set(have) - set(want))
        redated = sum(p in have and not same(want[p], have[p]) for p in want)
        if have or x.get('watched_episodes_count') != len(want):
            text = [f'{label} ' + ', '.join(f'S{a}E{b}' for a, b in v[:8]) + ('...' if len(v) > 8 else '')
                    for label, v in (('not marked:', lost), ('extra:', extra)) if v]
            text += [f'{redated} different dates'] if redated else []
            if text:
                report(s['title'], '; '.join(text))
    for kind, items in (('movie', watchlist['movies']), ('show', watchlist['shows'])):
        for p in items:
            if not find(kind, p):
                report(p['title'], 'missing from plan to watch')
    print(f'{len(movies)} movies, {sum(map(count, shows))} episodes and {sum(map(len, watchlist.values()))} planned titles checked, {problems} differences')


def changes():
    old, new = read('snapshot.json'), library()

    def flat(lib):
        return {(k, media(x)['ids']['simkl']): (f"{media(x)['title']} ({media(x).get('year')})", x['status'], x.get('user_rating'),
                                                x.get('last_watched_at'), x.get('watched_episodes_count') or 0, watched(x)) for k in LISTS for x in lib[k]}
    if old is None:
        print('First run: snapshot saved, nothing to compare yet.')
    else:
        a, b = flat(old), flat(new)
        for k in b.keys() - a.keys():
            print('  added  ', b[k][0], '-', b[k][1])
        for k in a.keys() - b.keys():
            print('  removed', a[k][0], '-', a[k][1])
        for k in a.keys() & b.keys():
            if a[k][1:] != b[k][1:]:
                print('  changed', b[k][0], f'- {a[k][1]} -> {b[k][1]}, episodes {a[k][4]} -> {b[k][4]}')
        if a == b:
            print('No changes.')
    save('snapshot.json', new)
    for k in LISTS:
        print(f'{k}:', dict(Counter(x['status'] for x in new[k])))


def main(args):
    simple = {'login': login, 'logout': logout, 'changes': changes}
    if len(args) == 1 and args[0] in simple:
        simple[args[0]]()
    elif len(args) == 2 and args[0] in ('dry-run', 'test', 'import'):
        run_import(*args)
    elif len(args) == 2 and args[0] == 'verify':
        verify(args[1])
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
