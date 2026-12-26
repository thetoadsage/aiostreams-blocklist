import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import aggregate
import counter
import update

KEY = 'wd1:' + 'a' * 32


def row(verdict='dead', hosts=None, n=1, at=100):
    return {'k': KEY, 'v': verdict, 'n': n, 'at': at, 'bk': hosts or []}


def seed_published(root, rows):
    previous = root / 'previous.ndjson'
    previous.write_bytes(aggregate.serialize(rows))
    files, manifest = update.prepare(previous)
    update.write_outputs(root, files, manifest)


class AggregationTests(unittest.TestCase):
    def test_rejects_duplicate_live_and_pinned_gist_before_fetch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            urls = ['https://gist.githubusercontent.com/owner/123/raw/blocks.ndjson',
                    'https://gist.githubusercontent.com/owner/123/raw/abc/blocks.ndjson']
            (root / 'sources.json').write_text(json.dumps(urls))
            with mock.patch.object(aggregate, 'ROOT', root), mock.patch.object(aggregate, 'load_baseline', return_value=[row()]), mock.patch.object(aggregate, 'fetch') as fetch:
                with self.assertRaisesRegex(ValueError, 'Duplicate source'):
                    aggregate.main()
                fetch.assert_not_called()

    def test_distinct_gist_files_and_contributors_remain_valid(self):
        aggregate.validate_sources(['https://gist.githubusercontent.com/owner/123/raw/a.ndjson',
                                    'https://gist.githubusercontent.com/owner/123/raw/b.ndjson',
                                    'https://gist.githubusercontent.com/other/456/raw/a.ndjson'])
        aggregate.validate_sources(json.loads((aggregate.ROOT / 'sources.json').read_text()))

    def test_invalid_source_configuration_fails_early(self):
        for urls in [[], {}, [1], ['http://example.com/a'], ['https://user:secret@example.com/a'],
                     ['https://example.com/a', 'https://example.com/a']]:
            with self.subTest(urls=urls), self.assertRaises(ValueError):
                aggregate.validate_sources(urls)

    def test_native_and_compressed_warden_are_equivalent(self):
        native = b'{"blocklist":1}\n' + json.dumps(row(hosts=['news.example.com'])).encode()
        warden = b'{"warden":1}\n' + json.dumps({
            'fp': KEY, 'deadAt': 100, 'n': 1, 'bk': ['news.example.com']}).encode()
        self.assertEqual(aggregate.parse(native), aggregate.parse(gzip.compress(warden)))

    def test_merge_matches_aiostreams_scope_severity_and_counts(self):
        merged = aggregate.merge([
            [row(hosts=['a.example'], n=999999999)],
            [row('fake', ['b.example'], n=5, at=200)]])
        self.assertEqual(merged, [row('fake', ['a.example', 'b.example'], n=1000000000, at=200)])
        self.assertEqual(aggregate.merge([merged, [row()]])[0]['bk'], [])

    def test_merge_does_not_recount_previous_runs(self):
        other = {**row(), 'k': 'nh1:' + 'b' * 40}
        self.assertEqual(len(aggregate.merge([[row(), other]])), 2)
        current = aggregate.merge([[row(n=3)]])
        self.assertEqual(current, [row(n=3)])
        self.assertEqual(aggregate.serialize(current), aggregate.serialize(aggregate.merge([[row(n=3)]])))

    def test_rejects_empty_invalid_and_truncated_sources(self):
        for body in [b'', b'<html>error</html>', b'{"warden":1}\n',
                     b'{"warden":1}\n{"fp":"invalid"}',
                     b'{"blocklist":1}\n{"k":', gzip.compress(b'{"warden":1}\n')[:-4]]:
            with self.subTest(body=body), self.assertRaises(Exception):
                aggregate.parse(body)

    def test_baseline_retained_when_sources_remove_entries(self):
        original = row(hosts=['original.example'], n=4)
        added = {**row(), 'k': 'nh1:' + 'b' * 40}
        first = aggregate.with_baseline([original], [row(hosts=['new.example'], n=2), added])
        self.assertEqual(len(first), 2)
        saved = next(r for r in first if r['k'] == KEY)
        self.assertEqual(saved['bk'], ['new.example', 'original.example'])
        self.assertEqual(saved['n'], 4)
        # Removing the baseline key upstream never removes the original block.
        self.assertEqual(aggregate.with_baseline([original], [added]), aggregate.merge([[original, added]]))
        self.assertEqual(first, aggregate.with_baseline([original], [row(hosts=['new.example'], n=2), added]))

    def test_corrupt_baseline_fails_before_fetching(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / aggregate.BASELINE_FILE
            path.parent.mkdir()
            path.write_bytes(gzip.compress(b'changed'))
            with mock.patch.object(aggregate, 'ROOT', root), mock.patch.object(aggregate, 'fetch') as fetch:
                with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                    aggregate.main()
                fetch.assert_not_called()

    def test_all_sources_unavailable_keeps_published_files_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'sources.json').write_text(json.dumps(['https://example.com/a', 'https://example.com/b']))
            snapshot = root / aggregate.SCREENER_SNAPSHOT
            snapshot.parent.mkdir()
            snapshot.write_bytes(aggregate.serialize([row()]))
            names = ['blocklist-all.ndjson', 'blocklist-all.ndjson.gz', 'manifest.json', counter.PATH]
            seed_published(root, [row()])
            before = {name: (root / name).read_bytes() for name in names}
            with mock.patch.object(aggregate, 'ROOT', root), mock.patch.object(aggregate, 'fetch', side_effect=ValueError('source unavailable')), mock.patch.object(aggregate, 'load_baseline', return_value=[row()]):
                with self.assertRaisesRegex(RuntimeError, 'Published files unchanged; no usable sources'):
                    aggregate.main()
            for name in names:
                self.assertEqual((root / name).read_bytes(), before[name])

    def test_partial_outage_publishes_healthy_source_and_preserves_old_entries(self):
        healthy, unavailable = 'https://example.com/a', 'https://example.com/b'
        new = {**row(), 'k': 'nh1:' + 'b' * 40}
        contributed = {**row('fake', ['retired.example'], n=4, at=200), 'k': 'wd1:' + 'd' * 32}

        def fetch(url, validators=None, response_meta=None):
            if url == healthy:
                return [new]
            raise ValueError('source unavailable')

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / 'cache'
            (root / 'sources.json').write_text(json.dumps([healthy, unavailable]))
            snapshot = root / aggregate.SCREENER_SNAPSHOT
            snapshot.parent.mkdir()
            snapshot.write_bytes(aggregate.serialize([row()]))
            seed_published(root, [row(), contributed])

            expired = aggregate.time.time() - aggregate.CACHE_MAX_AGE - 60
            with mock.patch.object(aggregate.time, 'time', return_value=expired), \
                    mock.patch.object(aggregate, 'fetch', return_value=[contributed]):
                aggregate.fetch_sources([unavailable], cache)

            with mock.patch.dict(aggregate.os.environ, {'AIOSTREAMS_SOURCE_CACHE': str(cache)}), \
                    mock.patch.object(aggregate, 'ROOT', root), \
                    mock.patch.object(aggregate, 'fetch', side_effect=fetch), \
                    mock.patch.object(aggregate, 'load_baseline', return_value=[row()]):
                aggregate.main()

            live_rows = aggregate.parse((root / 'blocklist-all.ndjson.gz').read_bytes())
            self.assertCountEqual(live_rows, [row(), contributed, new])
            report = json.loads((cache / 'source-report.json').read_text())
            self.assertEqual(report[unavailable]['fetch_error'], 'source unavailable')
            self.assertFalse(report[unavailable]['used_cache'])
            self.assertIsNone(report[unavailable]['unique_keys'])

    def test_source_cache_tracks_changes_falls_back_and_expires(self):
        url, other = 'https://example.com/a', 'https://example.com/b'
        extra = {**row(), 'k': 'nh1:' + 'b' * 40}
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            report = cache / 'source-report.json'
            with mock.patch.object(aggregate, 'fetch', return_value=[row()]):
                aggregate.fetch_sources([url, other], cache)
            with mock.patch.object(aggregate, 'fetch', return_value=[extra]):
                aggregate.fetch_sources([url], cache)
            entry = json.loads(report.read_text())[url]
            self.assertEqual((entry['additions'], entry['removals'], entry['exclusive_additions']), (1, 1, 1))
            self.assertTrue(entry['sharp_drop'])
            self.assertEqual(len(list(cache.glob('*.ndjson.gz'))), 1)
            with mock.patch.object(aggregate, 'fetch', side_effect=ValueError('invalid response')):
                self.assertEqual(aggregate.fetch_sources([url], cache), [[extra]])
                fallback = json.loads(report.read_text())[url]
                self.assertTrue(fallback['used_cache'])
                self.assertEqual(fallback['last_successful_fetch'], entry['last_successful_fetch'])
                with mock.patch.object(aggregate.time, 'time', return_value=aggregate.time.time() + 49 * 3600):
                    with self.assertRaisesRegex(RuntimeError, 'cache expired'):
                        aggregate.fetch_sources([url], cache)

    def test_compression_failure_preserves_published_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seed_published(root, [row()])
            (root / 'sources.json').write_text('["https://example.com/a"]')
            snapshot = root / aggregate.SCREENER_SNAPSHOT
            snapshot.parent.mkdir(exist_ok=True)
            snapshot.write_bytes(aggregate.serialize([row()]))
            names = ['blocklist-all.ndjson', 'blocklist-all.ndjson.gz', 'manifest.json', counter.PATH]
            before = {name: (root / name).read_bytes() for name in names}
            for error in (FileNotFoundError(), subprocess.CalledProcessError(1, 'gzip'),
                          subprocess.TimeoutExpired('gzip', 120)):
                with self.subTest(error=error), mock.patch.object(aggregate, 'ROOT', root), \
                        mock.patch.object(aggregate, 'load_baseline', return_value=[row()]), \
                        mock.patch.object(aggregate, 'fetch', return_value=[row(n=8)]), \
                        mock.patch.object(subprocess, 'check_output', side_effect=error):
                    with self.assertRaisesRegex(RuntimeError, 'GNU gzip'):
                        aggregate.main()
                    self.assertEqual(before, {name: (root / name).read_bytes() for name in names})

    def test_rsyncable_feed_ignores_environment(self):
        data = aggregate.serialize([dict(row(), k=f'wd1:{i:032x}') for i in range(4096)])
        with mock.patch.dict(os.environ, GZIP=''):
            expected = subprocess.check_output(['gzip', '--rsyncable', '-n', '-c'], input=data)
        with mock.patch.dict(os.environ, GZIP='-1'):
            files, _ = update.prepare_bytes(data)
        self.assertEqual(files['blocklist-all.ndjson.gz'], expected)
        self.assertEqual(gzip.decompress(expected), data)

    def test_successful_update_validates_and_preserves_native_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'sources.json').write_text('["https://example.com/a"]')
            rows = [row(), {**row(), 'k': 'nh1:' + 'b' * 40}]
            manual = {**row(), 'k': 'wd1:' + 'c' * 32, 'bk': ['eweka.nl']}
            retired = {**row('fake', ['retired.example']), 'k': 'wd1:' + 'd' * 32}
            seed_published(root, [retired])
            snapshot = root / aggregate.SCREENER_SNAPSHOT
            snapshot.parent.mkdir()
            snapshot.write_bytes(aggregate.serialize([manual]))
            with mock.patch.object(aggregate, 'ROOT', root), mock.patch.object(aggregate, 'fetch', return_value=rows), mock.patch.object(aggregate, 'load_baseline', return_value=[row()]):
                aggregate.main()
                first = (root / 'blocklist-all.ndjson.gz').read_bytes()
                aggregate.main()
                self.assertEqual((root / 'blocklist-all.ndjson.gz').read_bytes(), first)
            plain = (root / 'blocklist-all.ndjson').read_bytes()
            self.assertEqual(gzip.decompress((root / 'blocklist-all.ndjson.gz').read_bytes()), plain)
            self.assertEqual(len(aggregate.parse(plain)), 4)
            self.assertIn(manual, aggregate.parse(plain))
            self.assertIn(retired, aggregate.parse(plain))
            manifest = json.loads((root / 'manifest.json').read_text())
            self.assertEqual(manifest['entries'], 4)
            for name in ('blocklist-all.ndjson', 'blocklist-all.ndjson.gz'):
                body = (root / name).read_bytes()
                self.assertEqual(manifest['files'][name], {
                    'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()})
            self.assertEqual(manifest['aggregation']['mode'], 'cumulative-sources')
            image = ElementTree.parse(root / counter.PATH)
            self.assertEqual(image.findtext('{*}title'), '4 unique blocks')
            self.assertEqual([node.text for node in image.findall('.//{*}text[@class="digit"]')], ['4'])


class ManualUpdateTests(unittest.TestCase):
    def test_partial_export_keeps_baseline_scope_severity_and_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            export = root / 'partial.ndjson'
            extra = {**row(), 'k': 'nh1:' + 'b' * 40}
            export.write_bytes(aggregate.serialize([row('defective', ['new.example'], n=2), extra]))
            baseline = [row('dead', ['original.example'], n=4),
                        {**row(), 'k': 'wd1:' + 'c' * 32}]
            retired = {**row('fake', ['retired.example']), 'k': 'wd1:' + 'd' * 32}
            seed_published(root, [retired])
            with mock.patch.object(update, 'ROOT', root), mock.patch.object(aggregate, 'load_baseline', return_value=baseline), mock.patch.object(sys, 'argv', ['update.py', str(export)]):
                update.main()
            result = {r['k']: r for r in aggregate.parse((root / 'blocklist-all.ndjson').read_bytes())}
            self.assertEqual(len(result), 4)
            self.assertEqual(result[KEY], row('dead', ['new.example', 'original.example'], n=4))
            self.assertEqual(result[retired['k']], retired)
            self.assertEqual(gzip.decompress((root / 'blocklist-all.ndjson.gz').read_bytes()), (root / 'blocklist-all.ndjson').read_bytes())
            self.assertEqual(json.loads((root / 'manifest.json').read_text())['aggregation']['mode'], 'cumulative-export')
            self.assertEqual((root / counter.PATH).read_text(), counter.render(len(result)))

    def test_missing_or_corrupt_baseline_preserves_published_files(self):
        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                export = root / 'partial.ndjson'
                export.write_bytes(aggregate.serialize([row()]))
                if corrupt:
                    path = root / aggregate.BASELINE_FILE
                    path.parent.mkdir()
                    path.write_bytes(gzip.compress(b'changed'))
                names = ['blocklist-all.ndjson', 'blocklist-all.ndjson.gz', 'manifest.json']
                for name in names:
                    (root / name).write_bytes(b'original')
                with mock.patch.object(update, 'ROOT', root), mock.patch.object(sys, 'argv', ['update.py', str(export)]):
                    with self.assertRaises((OSError, ValueError)):
                        update.main()
                for name in names:
                    self.assertEqual((root / name).read_bytes(), b'original')


if __name__ == '__main__':
    unittest.main()
