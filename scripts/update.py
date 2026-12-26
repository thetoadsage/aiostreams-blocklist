#!/usr/bin/env python3
"""Add a native AIOStreams export to the permanent blocklist."""
import argparse
import collections
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess

import counter

ROOT = Path(__file__).resolve().parents[1]
HOST = re.compile(r"[a-zA-Z0-9.-]+")
KEY = re.compile(r"(?:wd1:[0-9a-f]{32}|nh1:[0-9a-f]{40}|btih:(?:[0-9a-f]{40}|[0-9a-f]{64}))")


def compress_feed(data):
    # Resynchronize after local edits so Git can delta-compress successive feeds.
    # Ignore inherited gzip options that could change the published bytes.
    env = os.environ.copy()
    env.pop('GZIP', None)
    try:
        return subprocess.check_output(
            ['gzip', '--rsyncable', '-n', '-c'], input=data, env=env, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError('Feed compression failed. Check GNU gzip --rsyncable on PATH.') from exc


def prepare(source):
    return prepare_bytes(source.read_bytes())


def prepare_bytes(data, protected=()):
    rows = (json.loads(line) for line in io.BytesIO(data) if line.strip())
    header = next(rows, None)
    if not isinstance(header, dict) or header.get('blocklist') != 1:
        raise ValueError('Expected a native AIOStreams blocklist:1 header')
    if set(header) != {'blocklist', 'updated'}:
        raise ValueError('Unexpected header fields; review before publishing')
    if type(header['updated']) is not int or header['updated'] < 0:
        raise ValueError('Invalid header timestamp')
    required = [{row['k']: row for row in group} for group in protected]
    ranks = ('defective', 'dead', 'mislabeled', 'fake')
    seen = set()
    kinds, verdicts = collections.Counter(), collections.Counter()
    for number, row in enumerate(rows, 2):
        if not isinstance(row, dict) or not {'k', 'v', 'n', 'at'} <= row.keys():
            raise ValueError(f'Incomplete record on line {number}')
        if set(row) - {'k', 'v', 'n', 'at', 'bk'}:
            raise ValueError(f'Unexpected fields on line {number}; review before publishing')
        key = row['k']
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise ValueError(f'Invalid release key on line {number}')
        if key in seen:
            raise ValueError(f'Duplicate key on line {number}; export deduplicated scope All')
        if row['v'] not in {'dead', 'defective', 'fake', 'mislabeled'}:
            raise ValueError(f'Invalid verdict on line {number}')
        if type(row['n']) is not int or not 1 <= row['n'] <= 1_000_000_000:
            raise ValueError(f'Invalid count on line {number}')
        if type(row['at']) is not int or row['at'] < 0:
            raise ValueError(f'Invalid timestamp on line {number}')
        if 'bk' in row and (not isinstance(row['bk'], list) or any(
            not isinstance(host, str) or not HOST.fullmatch(host)
            for host in row['bk']
        )):
            raise ValueError(f'Invalid provider hostname on line {number}')
        for group in required:
            old = group.pop(key, None)
            if old:
                scope = row.get('bk')
                if (row['n'] < old['n'] or ranks.index(row['v']) < ranks.index(old['v'])
                        or (scope and (not old['bk'] or not set(scope).issuperset(old['bk'])))):
                    raise ValueError(f'Weakened protected record: {key}')
        seen.add(key)
        kinds[key.split(':', 1)[0]] += 1
        verdicts[row['v']] += 1
    if any(required):
        raise ValueError('Missing protected records')
    if not seen:
        raise ValueError('Refusing to publish an empty blocklist')
    files = {'blocklist-all.ndjson': data, 'blocklist-all.ndjson.gz': compress_feed(data)}
    manifest = {
        'format': 'AIOStreams native NDJSON v1',
        'scope': 'all',
        'header_updated': header['updated'],
        'entries': len(seen),
        'key_types': dict(sorted(kinds.items())),
        'verdicts': dict(sorted(verdicts.items())),
        'files': {name: {'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}
                  for name, body in files.items()},
    }
    return files, manifest


def write_outputs(root, files, manifest):
    image = counter.render(manifest['entries'])
    image_path = root / counter.PATH
    image_path.parent.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (root / name).write_bytes(body)
    image_path.write_text(image, encoding='utf-8')
    (root / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('export', type=Path, help='Fresh native NDJSON export (scope All)')
    args = parser.parse_args()
    # Keep prepare() a format validator for the scheduled aggregation path.
    import aggregate
    baseline = aggregate.load_baseline(ROOT)
    previous = aggregate.load_published(ROOT)
    validated, _ = prepare(args.export)
    records = aggregate.with_baseline(baseline, aggregate.parse(validated['blocklist-all.ndjson']))
    records = aggregate.with_baseline(previous, records)
    files, manifest = aggregate.prepare_candidate(records, baseline, previous)
    manifest['aggregation'] = {
        'mode': 'cumulative-export',
        'baseline': {'file': aggregate.BASELINE_FILE, 'entries': len(baseline),
                     'sha256': aggregate.BASELINE_SHA256},
    }
    # All validation finishes before replacing any published files.
    write_outputs(ROOT, files, manifest)
    print(f"Validated and saved {manifest['entries']:,} unique entries")


if __name__ == '__main__':
    main()
