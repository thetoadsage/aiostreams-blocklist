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
    lines = [line for line in data.decode('utf-8').splitlines() if line.strip()]
    if not lines:
        raise ValueError('Empty source')
    header = json.loads(lines[0])
    if not isinstance(header, dict) or not (header.get('blocklist') == 1 or header.get('warden') == 1):
        raise ValueError('Missing native or Warden v1 header')
    rows = []
    ceiling = int(time.time()) + 86400
    for number, line in enumerate(lines[1:], 2):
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
        if not isinstance(hosts, list) or any(not isinstance(host, str) for host in hosts):
            raise ValueError(f'Line {number}: invalid provider scope')
        hosts = sorted({host.strip().lower() for host in hosts if host.strip()})
        rows.append({'k': key, 'v': verdict,
                     'n': integer(obj.get('n'), 1, 1, CAP),
                     'at': integer(obj.get('at' if native else 'deadAt'), 0, 0, ceiling),
                     'bk': hosts})
    if not rows:
        raise ValueError('Source has no records; refusing to interpret it as a deletion')
    return rows


def fetch(url):
    if not url.startswith('https://'):
        raise ValueError('Source URLs must use HTTPS')
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={'User-Agent': 'thetoadsage-aiostreams-blocklist'})
            with urllib.request.urlopen(request, timeout=45) as response:
                data = response.read(MAX_DOWNLOAD + 1)
            if len(data) > MAX_DOWNLOAD:
                raise ValueError('Source exceeds download size limit')
            rows = parse(data)
            print(f'{len(rows):,} records: {url}', flush=True)
            return rows
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def merge(groups):
    by_key = {}
    for rows in groups:
        for row in rows:
            key = row['k']
            if key not in by_key:
                by_key[key] = {**row, 'bk': list(row['bk'])}
                continue
            old = by_key[key]
            if SEVERITY[row['v']] > SEVERITY[old['v']]:
                old['v'] = row['v']
            old['n'] = min(CAP, old['n'] + row['n'])
            old['at'] = max(old['at'], row['at'])
            # AIOStreams treats absent/empty scope as applying everywhere.
            old['bk'] = sorted(set(old['bk']) | set(row['bk'])) if old['bk'] and row['bk'] else []
    return [by_key[key] for key in sorted(by_key)]


def serialize(records):
    if not records:
        raise ValueError('Refusing to publish an empty aggregate')
    header = {'blocklist': 1, 'updated': max(row['at'] for row in records)}
    rows = [{k: v for k, v in row.items() if k != 'bk' or v} for row in records]
    return ('\n'.join(json.dumps(row, separators=(',', ':')) for row in [header, *rows]) + '\n').encode()


def with_baseline(baseline, current):
    records = merge([baseline, current])
    # The baseline already aggregates historical upstream observations. Adding
    # its counts to current upstream counts would count overlapping evidence twice.
    counts = {}
    for row in [*baseline, *current]:
        counts[row['k']] = max(counts.get(row['k'], 0), row['n'])
    for row in records:
        row['n'] = counts[row['k']]
    return records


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


def fetch_sources(urls, cache_dir=None, permanent_keys=()):
    def timed_fetch(url):
        rows = fetch(url)
        return rows, time.time()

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
    key_counts = Counter(permanent_keys)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(timed_fetch, url) for url in urls]
        for url, future in zip(urls, futures):
            path = paths.get(url)
            cached = None
            fetched_at = None
            if path is not None:
                try:
                    data = path.read_bytes()
                    modified_at = path.stat().st_mtime
                    cached = parse(data)
                    fetched_at = modified_at
                except FileNotFoundError:
                    pass
                except (OSError, ValueError, EOFError, zlib.error) as error:
                    print(f'Warning: unreadable cache for {url}: {error}', flush=True)
            old_keys = {row['k'] for row in cached} if cached is not None else None
            rows = None
            used_cache = False
            error_text = None
            try:
                rows, fetched_at = future.result()
            except Exception as error:
                error_text = str(error)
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
                    write_private(path, gzip.compress(serialize(rows), mtime=0), fetched_at)

            keys = {row['k'] for row in rows} if rows is not None else None
            added = keys - old_keys if keys is not None and old_keys is not None else None
            removed = len(old_keys - keys) if keys is not None and old_keys is not None else None
            sharp_drop = removed is not None and removed * 5 >= len(old_keys)
            if sharp_drop:
                print(f'Warning: source lost {removed:,} of {len(old_keys):,} keys: {url}', flush=True)
            report[url] = {
                'last_successful_fetch': datetime.fromtimestamp(fetched_at, timezone.utc).isoformat() if fetched_at is not None else None,
                'unique_keys': len(keys) if keys is not None else None,
                'additions': len(added) if added is not None else None,
                'removals': removed,
                'sharp_drop': sharp_drop,
                'used_cache': used_cache,
                'fetch_error': error_text,
            }
            if rows is not None:
                groups.append(rows)
                key_counts.update(keys)
                additions_by_source[url] = added
    if cache_dir is not None:
        for url, entry in report.items():
            added = additions_by_source.get(url)
            entry['exclusive_additions'] = (
                sum(key_counts[key] == 1 for key in added) if added is not None and not errors else None
            )
        write_private(cache_dir / 'source-report.json', (json.dumps(report, indent=2) + '\n').encode())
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
    groups = fetch_sources(urls, Path(cache) if cache else None, permanent_keys)
    records = with_baseline(with_baseline(baseline, merge(groups)), snapshot)
    records = with_baseline(previous, records)
    with tempfile.TemporaryDirectory() as directory:
        export = Path(directory) / 'aggregate.ndjson'
        export.write_bytes(serialize(records))
        files, manifest = update.prepare(export)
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
