#!/usr/bin/env python3
"""Add current public sources to the permanent blocklist."""
from collections import Counter
import concurrent.futures
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import tempfile
import urllib.error
import time
import urllib.request
from urllib.parse import urlsplit
import zlib

import update

ROOT = Path(__file__).resolve().parents[1]
SEVERITY = {'defective': 1, 'dead': 2, 'mislabeled': 3, 'fake': 4}
MAX_DOWNLOAD = 64 * 1024 * 1024
MAX_DECOMPRESSED = 256 * 1024 * 1024
CAP = 1_000_000_000
BASELINE_FILE = 'baseline/original.ndjson.gz'
BASELINE_SHA256 = '5816235d98fd2e8735c5d08acc19932b2bf388e35a63032d52a322857c9b95f9'
SCREENER_SNAPSHOT = 'baseline/ibbylabs-screener.ndjson'
PUBLISHED_FEED = 'blocklist-all.ndjson.gz'
CACHE_MAX_AGE = 48 * 3600
CACHE_FILE = re.compile(r'[0-9a-f]{64}\.ndjson\.gz')


def load_baseline(root=None):
    data = gzip.decompress(((ROOT if root is None else root) / BASELINE_FILE).read_bytes())
    if hashlib.sha256(data).hexdigest() != BASELINE_SHA256:
        raise ValueError('Original baseline checksum mismatch; published files unchanged')
    return parse(data)


def load_published(root):
    manifest = json.loads((root / 'manifest.json').read_text())
    data = (root / PUBLISHED_FEED).read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest['files'][PUBLISHED_FEED]['sha256']:
        raise ValueError('Previous feed checksum mismatch; published files unchanged')
    return parse(data)


def validate_sources(urls):
    if not isinstance(urls, list) or not urls or any(not isinstance(url, str) for url in urls):
        raise ValueError('Expected a nonempty list of source URLs')
    identities = set()
    for url in urls:
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError('Source URLs must use HTTPS without credentials')
        identity = url
        # A pinned revision and the live URL still represent one contributor's
        # same file, not independent observations. Reject both before fetching.
        parts = parsed.path.strip('/').split('/')
        if parsed.hostname.lower() == 'gist.githubusercontent.com' and len(parts) in (4, 5) and parts[2] == 'raw':
            identity = ('gist', parts[1].lower(), parts[-1])
        if identity in identities:
            raise ValueError('Duplicate source URL or Gist file')
        identities.add(identity)


def integer(value, fallback, low, high):
    if type(value) not in (int, float) or not math.isfinite(value):
        return fallback
    return min(high, max(low, math.floor(value)))


def parse(data):
    if data[:2] == b'\x1f\x8b':
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            data = stream.read(MAX_DECOMPRESSED + 1)
    if len(data) > MAX_DECOMPRESSED:
        raise ValueError('Decompressed source exceeds size limit')
    lines = (line for line in io.BytesIO(data) if line.strip())
    first = next(lines, None)
    if not first:
        raise ValueError('Empty source')
    header = json.loads(first)
    if not isinstance(header, dict) or not (header.get('blocklist') == 1 or header.get('warden') == 1):
        raise ValueError('Missing native or Warden v1 header')
    rows = []
    ceiling = int(time.time()) + 86400
    for number, line in enumerate(lines, 2):
        obj = json.loads(line)
        if not isinstance(obj, dict):
            raise ValueError(f'Line {number}: expected an object')
        native = 'k' in obj
        key = obj.get('k') if native else obj.get('fp')
        verdict = obj.get('v') if native else 'dead'
        if not isinstance(key, str) or not update.KEY.fullmatch(key):
            raise ValueError(f'Line {number}: invalid key')
        if not native and not key.startswith('wd1:'):
            raise ValueError(f'Line {number}: non-Warden fingerprint')
        if not isinstance(verdict, str) or verdict not in SEVERITY:
            raise ValueError(f'Line {number}: invalid verdict')
        hosts = obj.get('bk', [])
        if not isinstance(hosts, list) or any(not isinstance(host, str) or not update.HOST.fullmatch(host.strip()) for host in hosts):
            raise ValueError(f'Line {number}: invalid provider scope')
        hosts = sorted({host.strip().lower() for host in hosts if host.strip()})
        rows.append({'k': key, 'v': verdict,
                     'n': integer(obj.get('n'), 1, 1, CAP),
                     'at': integer(obj.get('at' if native else 'deadAt'), 0, 0, ceiling),
                     'bk': hosts})
    if not rows:
        raise ValueError('Source has no records; refusing to interpret it as a deletion')
    return rows


def fetch(url, validators=None, response_meta=None):
    if not url.startswith('https://'):
        raise ValueError('Source URLs must use HTTPS')
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={'User-Agent': 'thetoadsage-aiostreams-blocklist'})
            if validators:
                for key, value in validators.items():
                    request.add_header(key, value)
            with urllib.request.urlopen(request, timeout=45) as response:
                data = response.read(MAX_DOWNLOAD + 1)
                if response_meta is not None:
                    response_meta.clear()
                    for key, name in [('If-None-Match', 'ETag'), ('If-Modified-Since', 'Last-Modified')]:
                        if response.headers.get(name):
                            response_meta[key] = response.headers[name]
            if len(data) > MAX_DOWNLOAD:
                raise ValueError('Source exceeds download size limit')
            rows = parse(data)
            print(f'{len(rows):,} records: {url}', flush=True)
            return rows
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 304 and validators:
                exc.close()
                return None
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def accumulate(by_key, groups, historical=False):
    for rows in groups:
        for row in rows:
            key = row['k']
            if key not in by_key:
                by_key[key] = {**row, 'bk': list(row['bk'])}
                continue
            old = by_key[key]
            if SEVERITY[row['v']] > SEVERITY[old['v']]:
                old['v'] = row['v']
            old['n'] = max(old['n'], row['n']) if historical else min(CAP, old['n'] + row['n'])
            old['at'] = max(old['at'], row['at'])
            # AIOStreams treats absent/empty scope as applying everywhere.
            old['bk'] = sorted(set(old['bk']) | set(row['bk'])) if old['bk'] and row['bk'] else []


def merge(groups):
    by_key = {}
    accumulate(by_key, groups)
    return [by_key[key] for key in sorted(by_key)]


def serialize(records):
    if not records:
        raise ValueError('Refusing to publish an empty aggregate')
    header = {'blocklist': 1, 'updated': max(row['at'] for row in records)}
    output = io.BytesIO()
    output.write((json.dumps(header, separators=(',', ':')) + '\n').encode())
    for row in records:
        item = row if row['bk'] else {k: v for k, v in row.items() if k != 'bk'}
        output.write((json.dumps(item, separators=(',', ':')) + '\n').encode())
    return output.getvalue()


def with_baseline(baseline, current):
    index = {}
    accumulate(index, (baseline, current), historical=True)
    return [index[key] for key in sorted(index)]


def prepare_candidate(records, *protected):
    files, manifest = update.prepare_bytes(serialize(records), protected)
    if gzip.decompress(files[PUBLISHED_FEED]) != files['blocklist-all.ndjson']:
        raise ValueError('Compressed feed differs from plain feed')
    return files, manifest


def write_private(path, data, modified_at=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            if modified_at is not None:
                os.utime(temporary, (modified_at, modified_at))
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def fetch_sources(urls, cache_dir=None, permanent_keys=(), index=None):
    previous = {}
    if cache_dir:
        try:
            previous = json.loads((cache_dir / 'source-report.json').read_text())
        except (OSError, ValueError):
            pass

    def timed_fetch(url):
        prior = previous.get(url, {})
        validators = prior.get('validators', {})
        metadata = {}
        path = paths.get(url)
        if validators and path and path.exists():
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() == prior.get('digest'):
                rows = fetch(url, validators, metadata)
                if rows is None:
                    return None, time.time(), validators, True
                return rows, time.time(), metadata, False
        rows = fetch(url, None, metadata) if path else fetch(url)
        return rows, time.time(), metadata, False

    paths = {}
    if cache_dir is not None:
        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        paths = {url: cache_dir / (hashlib.sha256(url.encode()).hexdigest() + '.ndjson.gz') for url in urls}
        active_paths = set(paths.values())
        for path in cache_dir.iterdir():
            if CACHE_FILE.fullmatch(path.name) and path not in active_paths:
                path.unlink()
    groups = []
    errors = []
    report = {}
    additions_by_source = {}
    key_counts = Counter()
    source_keys = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(timed_fetch, url): url for url in urls}
        for future in concurrent.futures.as_completed(futures):
            url = futures.pop(future)
            prior = previous.get(url, {})
            validators = prior.get('validators', {})
            digest = prior.get('digest')
            unchanged = False
            path = paths.get(url)
            cached = None
            fetched_at = None
            if path is not None:
                try:
                    data = path.read_bytes()
                    modified_at = path.stat().st_mtime
                    cached = parse(data) if not digest or hashlib.sha256(data).hexdigest() == digest else None
                    fetched_at = modified_at if cached else None
                except FileNotFoundError:
                    pass
                except (OSError, ValueError, EOFError, zlib.error) as error:
                    print(f'Warning: unreadable cache for {url}: {error}', flush=True)
            old_keys = {row['k'] for row in cached} if cached is not None else None
            rows = None
            used_cache = False
            error_text = None
            try:
                rows, fetched_at, validators, unchanged = future.result()
                if unchanged:
                    if cached is None:
                        raise ValueError('No validated snapshot for HTTP 304')
                    rows = cached
                if old_keys and len(rows) >= len(old_keys) + 10000:
                    if len({r['k'] for r in rows}) >= max(len(old_keys) * 5, len(old_keys) + 10000):
                        raise ValueError('Unexpected source growth; review before accepting')

            except Exception as error:
                rows = None
                unchanged = False
                error_text = str(error) or type(error).__name__
                validators = prior.get('validators', {})
                if cached:
                    fetched_at = modified_at
                if cached is not None and 0 <= time.time() - fetched_at <= CACHE_MAX_AGE:
                    rows = cached
                    used_cache = True
                    print(f'Warning: using cached source {url}: {error}', flush=True)
                else:
                    reason = 'cache expired or timestamp invalid' if cached is not None else 'no valid cache'
                    failure = f'{url}: {error} ({reason})'
                    errors.append(failure)
                    print(f'Warning: skipping unavailable source {failure}', flush=True)
            else:
                if path is not None:
                    if unchanged:
                        os.utime(path, (fetched_at, fetched_at))
                    else:
                        body = gzip.compress(serialize(rows), mtime=0)
                        digest = hashlib.sha256(body).hexdigest()
                        write_private(path, body, fetched_at)

            keys = {row['k'] for row in rows} if rows is not None else None
            added = keys - old_keys if keys is not None and old_keys is not None else None
            removed = len(old_keys - keys) if keys is not None and old_keys is not None else None
            sharp_drop = removed is not None and removed * 5 >= len(old_keys)
            if sharp_drop:
                print(f'Warning: source lost {removed:,} of {len(old_keys):,} keys: {url}', flush=True)
            stamp = datetime.fromtimestamp(fetched_at, timezone.utc).isoformat() if fetched_at else None
            report[url] = {
                'digest': digest, 'validators': validators, 'revalidated': unchanged,
                'consecutive_failures': prior.get('consecutive_failures', 0) + 1 if error_text else 0,
                'last_change': stamp if digest != prior.get('digest') else prior.get('last_change'),
                'peak_keys': max(prior.get('peak_keys', 0), len(keys or ())),
                'last_successful_fetch': stamp or prior.get('last_successful_fetch'),
                'unique_keys': len(keys) if keys is not None else None,
                'additions': len(added) if added is not None else None,
                'removals': removed,
                'sharp_drop': sharp_drop,
                'used_cache': used_cache,
                'fetch_error': error_text,
            }
            if rows is not None:
                if index is None:
                    groups.append(rows)
                else:
                    accumulate(index, (rows,))
                    groups.append(len(rows))
                if cache_dir:
                    source_keys[url] = keys
                    key_counts.update(keys)
                    additions_by_source[url] = added
    if cache_dir is not None:
        for url, entry in report.items():
            added = additions_by_source.get(url)
            if url in source_keys:
                keys = source_keys[url]
                exclusive = sum(key_counts[key] == 1 for key in keys)
                entry['exclusive_keys'] = exclusive if not errors else None
                entry['overlap_percent'] = round(100 * (1 - exclusive / len(keys)), 2) if not errors else None
                entry['new_since_publication'] = sum(k not in permanent_keys for k in keys)
            entry['exclusive_additions'] = (
                sum(key_counts[key] == 1 and key not in permanent_keys for key in added) if added is not None and not errors else None
            )
        history_path = cache_dir / 'source-history.json'
        try:
            history = json.loads(history_path.read_text())
        except (OSError, ValueError):
            history = []
        fields = ('unique_keys', 'exclusive_keys', 'new_since_publication', 'consecutive_failures')
        history.append({'at': datetime.now(timezone.utc).isoformat(),
                        'sources': {url: {k: info.get(k) for k in fields} for url, info in report.items()}})
        write_private(history_path, json.dumps(history[-120:]).encode())
        write_private(cache_dir / 'source-report.json', (json.dumps(report, indent=2, sort_keys=True) + '\n').encode())
    if not groups:
        raise RuntimeError('Published files unchanged; no usable sources:\n' + '\n'.join(errors))
    return groups


def main():
    baseline = load_baseline()
    urls = json.loads((ROOT / 'sources.json').read_text())
    validate_sources(urls)
    previous = load_published(ROOT)
    snapshot = parse((ROOT / SCREENER_SNAPSHOT).read_bytes())
    cache = os.environ.get('AIOSTREAMS_SOURCE_CACHE')
    permanent_keys = {row['k'] for group in (baseline, previous, snapshot) for row in group} if cache else ()
    index = {}
    groups = fetch_sources(urls, Path(cache) if cache else None, permanent_keys, index)
    del permanent_keys
    accumulate(index, (baseline, snapshot, previous), historical=True)
    records = [index[key] for key in sorted(index)]
    del index
    files, manifest = prepare_candidate(records, baseline, previous, snapshot)
    manifest['aggregation'] = {
        'mode': 'cumulative-sources', 'source_count': len(urls), 'sources': urls,
        'baseline': {'file': BASELINE_FILE, 'entries': len(baseline), 'sha256': BASELINE_SHA256},
        'manual_snapshot': {'file': SCREENER_SNAPSHOT, 'entries': len(snapshot)},
    }
    # Only validated source data and previously published records reach the feed.
    update.write_outputs(ROOT, files, manifest)
    print(f'Published {len(records):,} unique keys using {len(groups)} of {len(urls)} configured sources')


if __name__ == '__main__':
    main()
