"""Offline tests with made-up data. Nothing contacts Simkl."""
import builtins
import json
import os
import tempfile
import unittest
import zipfile
from unittest import mock

import trakt_to_simkl as t


def title(name, n):
    return {'title': name, 'year': 2000 + n, 'ids': {'trakt': n, 'imdb': f'tt{n}', 'tmdb': n, 'slug': name}}


def play(kind, obj, when, ep=None):
    h = {'type': kind, 'watched_at': when, ('movie' if kind == 'movie' else 'show'): obj}
    return {**h, 'episode': {'season': ep[0], 'number': ep[1]}} if ep else h


D1, D2 = '2020-01-01T10:00:00.000Z', '2021-01-01T10:00:00.000Z'
FILM, SHOW, LATER = title('Film', 1), title('Show', 2), title('Later', 3)


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.zip, self.sent = os.path.join(tmp.name, 'export.zip'), []
        with zipfile.ZipFile(self.zip, 'w') as z:
            z.writestr('watched-history-1.json', json.dumps([play('movie', FILM, D2), play('movie', FILM, D1), play('episode', SHOW, D1, (1, 1))]))
            z.writestr('watched-history-2.json', json.dumps([play('episode', SHOW, D2, (1, 1)), play('episode', SHOW, D1, (2, 3))]))
            z.writestr('ratings-movies.json', json.dumps([{'rating': 9, 'movie': FILM}]))
            z.writestr('lists-watchlist.json', json.dumps([{'type': 'movie', 'movie': FILM}, {'type': 'movie', 'movie': LATER}]))
        self.out = []
        for p in (mock.patch.object(t, 'CONFIG', os.path.join(tmp.name, 'config')), mock.patch.object(t.time, 'sleep'),
                  mock.patch.object(builtins, 'print', lambda *a, **k: self.out.append(' '.join(map(str, a)))),
                  mock.patch.dict(os.environ, {'SIMKL_CLIENT_ID': 'example'}), mock.patch.object(t, 'http', self.http)):
            p.start()
            self.addCleanup(p.stop)
        self.status = 201
        self.lib = {'movies': [{'status': 'completed', 'last_watched_at': '2021-01-01T10:00:00Z', 'movie': {**FILM, 'ids': {'simkl': 10, 'imdb': 'tt1'}}},
                               {'status': 'plantowatch', 'movie': {**LATER, 'ids': {'simkl': 12, 'imdb': 'tt3'}}}],
                    'shows': [{'status': 'watching', 'watched_episodes_count': 2, 'show': {**SHOW, 'ids': {'simkl': 11, 'tmdb': '2'}},
                               'seasons': [{'number': 1, 'episodes': [{'number': 1, 'watched_at': D2}]}, {'number': 2, 'episodes': [{'number': 3, 'watched_at': D1}]}]}],
                    'anime': []}
        t.save('token.json', {'access_token': 'fake'})

    def http(self, method, endpoint, params=None, body=None, form=None, auth=None):
        if endpoint.startswith('/sync/all-items/'):
            kind = endpoint.rsplit('/', 1)[1]
            return 200, json.loads(json.dumps({kind: self.lib[kind]}))
        self.sent.append((endpoint, body or form))
        return (200 if endpoint == '/oauth2/revoke' else self.status), {'not_found': {}}

    def run_cmd(self, *args, answer='no'):
        with mock.patch.object(builtins, 'input', lambda _: answer):
            t.main(list(args))

    def test_load_keeps_latest_dates_ratings_and_unwatched_watchlist(self):
        movies, shows, planned = t.load(self.zip)
        self.assertEqual((len(movies), movies[0]['watched_at'], movies[0]['rating']), (1, D2, 9))
        self.assertEqual(shows[0]['seasons'], [{'number': 1, 'episodes': [{'number': 1, 'watched_at': D2}]}, {'number': 2, 'episodes': [{'number': 3, 'watched_at': D1}]}])
        self.assertEqual([m['title'] for m in planned['movies']], ['Later'])

    def test_batches_keep_everything_once(self):
        movies = [{'title': str(i)} for i in range(120)]
        shows = [{'title': str(i), 'seasons': [{'number': 1, 'episodes': [{}] * 90}]} for i in range(5)]
        out = t.batches(movies, shows, {'movies': [], 'shows': []})
        self.assertEqual([len(b.get('movies') or b['shows']) for _, b in out], [50, 50, 20, 2, 2, 1])

    def test_dry_run_and_cancel_send_nothing(self):
        self.run_cmd('dry-run', self.zip)
        with self.assertRaises(SystemExit):
            self.run_cmd('import', self.zip)
        self.assertEqual(self.sent, [])

    def test_import_sends_all_and_stops_on_error(self):
        self.run_cmd('import', self.zip, answer='yes')
        self.assertEqual([e for e, _ in self.sent], ['/sync/history', '/sync/history', '/sync/add-to-list'])
        self.assertIn(' 0 differences', self.out[-1])
        self.sent, self.status = [], 403
        with self.assertRaises(SystemExit):
            self.run_cmd('import', self.zip, answer='yes')
        self.assertEqual(len(self.sent), 1)

    def test_import_logs_in_first_when_needed(self):
        os.remove(t.path('token.json'))
        with mock.patch.object(t, 'login', lambda: t.save('token.json', {'access_token': 'new'})):
            self.run_cmd('import', self.zip, answer='yes')
        self.assertEqual((t.token(), len(self.sent)), ('new', 3))

    def test_verify(self):
        self.run_cmd('verify', self.zip)
        self.assertIn(' 0 differences', self.out[-1])
        self.lib['shows'][0]['seasons'].pop()
        self.lib['movies'].pop(0)
        self.run_cmd('verify', self.zip)
        self.assertIn(' 2 differences', self.out[-1])
        self.assertEqual(self.sent, [])

    def test_changes(self):
        self.run_cmd('changes')
        self.run_cmd('changes')
        self.assertIn('No changes.', self.out)
        self.lib['movies'].pop()
        self.run_cmd('changes')
        self.assertTrue(any('removed Later' in line for line in self.out))

    def test_private_files_and_logout(self):
        self.assertEqual(os.stat(t.path('token.json')).st_mode & 0o777, 0o600)
        self.run_cmd('logout')
        self.assertFalse(os.path.exists(t.path('token.json')))


if __name__ == '__main__':
    unittest.main()
