import gzip
import io
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import aggregate
import backup
import health
import source
import update

URL = 'https://example.org/feed'


def row(i=0):
    return dict(k=f'wd1:{i:032x}', n=3, at=100, v='fake', bk=[])


class Reliability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / 'source-cache'

    def test_protection(self):
        for change in [dict(n=1), dict(v='dead'), dict(bk=['a']), dict(k=row(1)['k'])]:
            with self.assertRaises(ValueError):
                aggregate.prepare_candidate([{**row(), **change}], [row()])
        with self.assertRaises(ValueError):
            aggregate.prepare_candidate([{**row(), 'bk': ['a']}], [{**row(), 'bk': ['a', 'b']}])
        with mock.patch.object(update, 'compress_feed', return_value=gzip.compress(b'wrong')):
            with self.assertRaises(ValueError):
                aggregate.prepare_candidate([row()])

    def test_merge_order(self):
        rng = random.Random(12)
        rows = [{**row(rng.randrange(12)), 'n': rng.randrange(1, 10),
                 'v': rng.choice(list(aggregate.SEVERITY)), 'bk': [str(rng.randrange(5))]}
                for _ in range(200)]
        first = aggregate.merge([rows])
        rng.shuffle(rows)
        self.assertEqual(first, aggregate.merge([rows]))
        self.assertEqual(first, aggregate.with_baseline(first, first))

    def test_invalid_scope(self):
        for host in [' ', 'bad/path']:
            with self.assertRaises(ValueError):
                aggregate.parse(aggregate.serialize([{**row(), 'bk': [host]}]))

    def test_conditional_request_and_recovery(self):
        response = io.BytesIO(aggregate.serialize([row()]))
        response.headers = {'ETag': '"abc"', 'Last-Modified': 'yesterday'}
        unchanged = urllib.error.HTTPError(URL, 304, '', {}, None)
        with mock.patch('urllib.request.urlopen', side_effect=[response, unchanged]) as request:
            aggregate.fetch_sources([URL], self.cache)
            self.assertEqual(aggregate.fetch_sources([URL], self.cache), [[row()]])
            headers = dict(request.call_args.args[0].header_items())
            self.assertEqual(headers['If-none-match'], '"abc"')
            self.assertEqual(headers['If-modified-since'], 'yesterday')
        path = next(self.cache.glob('*.gz'))
        path.write_bytes(aggregate.serialize([row(1)]))
        with mock.patch.object(aggregate, 'fetch', return_value=[row()]) as fetch:
            aggregate.fetch_sources([URL], self.cache)
            self.assertIsNone(fetch.call_args.args[1])

    def test_growth_degrades_then_expires(self):
        with mock.patch.object(aggregate, 'fetch', return_value=[row()]):
            aggregate.fetch_sources([URL], self.cache)
        with mock.patch.object(aggregate, 'fetch', return_value=[row(i) for i in range(10001)]):
            self.assertEqual(aggregate.fetch_sources([URL], self.cache), [[row()]])
            health.record(self.root, 0, 'updated', 'abc', 'today', 'complete')
            self.assertIn('degraded', health.check(self.root)[1])
            with mock.patch.object(aggregate.time, 'time', return_value=aggregate.time.time()+180000):
                with self.assertRaises(RuntimeError):
                    aggregate.fetch_sources([URL], self.cache)

    def test_preview(self):
        with mock.patch.object(aggregate, 'fetch', return_value=[row(), row(), row(1)]), \
                mock.patch.object(aggregate, 'load_published', return_value=[row()]):
            self.assertEqual(source.preview(URL), dict(submitted=3, duplicates=1, already_known=1,
                                                       new=1, projected_total=2))

    def test_restore(self):
        data = aggregate.serialize([row()])
        files, manifest = update.prepare_bytes(data)
        manifest['aggregation'] = {'baseline': manifest['files']['blocklist-all.ndjson']}
        files.update({backup.BASELINE: gzip.compress(data), 'manifest.json': json.dumps(manifest).encode(),
                      'sources.json': b'[]', aggregate.SCREENER_SNAPSHOT: data})
        archive = self.root / 'backup.tar.gz'
        with mock.patch.object(backup.subprocess, 'check_output',
                               side_effect=lambda args: files[args[-1].split(':')[1]]):
            backup.create_archive('repo', 'a'*40, archive)
        backup.restore(archive, self.root / 'restored')
        self.assertEqual((self.root / 'restored/blocklist-all.ndjson').read_bytes(), data)
        with self.assertRaises(FileExistsError):
            backup.restore(archive, self.root / 'restored')

    def test_retention_protects_verified_copy(self):
        names = [f'aiostreams-blocklist-{i:040x}.tar.gz' for i in range(7)]
        listing = [{'Path': name, 'ModTime': f'2026-01-0{i+1}T00:00:00Z'} for i, name in enumerate(names)]
        with mock.patch.object(backup.subprocess, 'check_output', return_value=json.dumps(listing)), \
                mock.patch.object(backup.subprocess, 'run') as run:
            backup.prune_archives('remote:', 'remote:', names[0])
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][-1], 'remote:' + names[1])
