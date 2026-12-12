#!/usr/bin/env python3
"""Back up the last successfully published blocklist to Google Drive."""
import argparse
from datetime import datetime
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from health import last_success, read_state

FEED = 'blocklist-all.ndjson.gz'
BASELINE = 'baseline/original.ndjson.gz'
PATHS = (FEED, 'manifest.json', 'sources.json', BASELINE, 'baseline/ibbylabs-screener.ndjson')
ARCHIVE_NAME = re.compile(r'aiostreams-blocklist-(?:[0-9a-f]{12}|[0-9a-f]{40})\.tar\.gz')
KEEP_ARCHIVES = 5


def create_archive(repository, commit, archive):
    files = {
        path: subprocess.check_output(['git', f'--git-dir={repository}', 'show', f'{commit}:{path}'])
        for path in PATHS
    }
    manifest = json.loads(files['manifest.json'])
    if hashlib.sha256(files[FEED]).hexdigest() != manifest['files'][FEED]['sha256']:
        raise ValueError('Published feed failed its manifest checksum')
    if hashlib.sha256(gzip.decompress(files[BASELINE])).hexdigest() != manifest['aggregation']['baseline']['sha256']:
        raise ValueError('Original baseline failed its manifest checksum')
    files['commit.txt'] = (commit + '\n').encode()
    with archive.open('wb') as stream, gzip.GzipFile(filename='', fileobj=stream, mode='wb', mtime=0) as zipped:
        with tarfile.open(fileobj=zipped, mode='w') as bundle:
            for path, data in files.items():
                entry = tarfile.TarInfo(path)
                entry.size = len(data)
                bundle.addfile(entry, io.BytesIO(data))


def restore(archive, directory):
    """Rebuild both subscription files in a new directory using only known members."""
    with tarfile.open(archive, 'r:gz') as bundle:
        members = bundle.getmembers()
        expected = set(PATHS) | {'commit.txt'}
        if (len(members) != len(expected) or {item.name for item in members} != expected
                or any(not item.isfile() for item in members)):
            raise ValueError('Unexpected backup contents')
        data = {item.name: bundle.extractfile(item).read() for item in members}
    manifest = json.loads(data['manifest.json'])
    plain = 'blocklist-all.ndjson'
    data[plain] = gzip.decompress(data[FEED])
    for name in (plain, FEED):
        if hashlib.sha256(data[name]).hexdigest() != manifest['files'][name]['sha256']:
            raise ValueError(f'Invalid restored checksum for {name}')
    if hashlib.sha256(gzip.decompress(data[BASELINE])).hexdigest() != manifest['aggregation']['baseline']['sha256']:
        raise ValueError('Invalid restored baseline')
    lines = io.BytesIO(data[plain])
    if json.loads(next(lines)).get('blocklist') != 1:
        raise ValueError('Invalid feed header')
    keys = {json.loads(line)['k'] for line in lines}
    if not keys or len(keys) != manifest['entries']:
        raise ValueError('Invalid restored entry count')
    directory.mkdir(mode=0o700)
    for name, body in data.items():
        path = directory / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(body)


def prune_archives(destination, remote_prefix, verified_name):
    listing = json.loads(subprocess.check_output(['rclone', 'lsjson', '--files-only', destination]))
    archives = {}
    for entry in listing:
        name = entry['Path']
        if ARCHIVE_NAME.fullmatch(name):
            if name in archives:
                raise ValueError(f'Duplicate Drive backup name: {name}')
            archives[name] = datetime.fromisoformat(entry['ModTime'].replace('Z', '+00:00'))
    if verified_name not in archives:
        raise ValueError(f'Verified archive missing from Drive folder listing: {verified_name}')
    newest_first = sorted(archives, key=lambda name: (archives[name], name), reverse=True)
    for name in newest_first[KEEP_ARCHIVES:]:
        if name == verified_name:
            continue
        subprocess.run(['rclone', 'deletefile', '--drive-use-trash=true', remote_prefix + name], check=True)
        print(f'Moved old Drive backup to Trash: {name}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app_dir', type=Path)
    parser.add_argument('destination', help='rclone Drive remote and folder, such as gdrive:Backups')
    args = parser.parse_args()
    _, commit = last_success(read_state(args.app_dir / 'last-run.json'))
    if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('No valid last successful blocklist commit recorded')
    if ':' not in args.destination or not args.destination.partition(':')[0]:
        parser.error('destination must name a configured rclone remote')
    with tempfile.TemporaryDirectory() as directory:
        archive = Path(directory) / f'aiostreams-blocklist-{commit}.tar.gz'
        create_archive(args.app_dir / 'repository.git', commit, archive)
        destination = args.destination.rstrip('/')
        remote_prefix = destination if destination.endswith(':') else destination + '/'
        remote = remote_prefix + archive.name
        subprocess.run(['rclone', 'copyto', '--ignore-existing', str(archive), remote], check=True)
        metadata = json.loads(subprocess.check_output(['rclone', 'lsjson', '--stat', '--hash', remote]))
        digest = hashlib.md5(archive.read_bytes()).hexdigest()
        if metadata['Size'] != archive.stat().st_size or metadata.get('Hashes', {}).get('md5') != digest:
            raise ValueError(f'Drive backup checksum verification failed for {archive.name}')
        print(f'Verified Drive backup {archive.name}')
        recovered = Path(directory) / 'download.tar.gz'
        subprocess.run(['rclone', 'copyto', remote, str(recovered)], check=True)
        if recovered.read_bytes() != archive.read_bytes():
            raise ValueError('Backup download differs from original')
        restore(recovered, Path(directory) / 'restore')
        marker = args.app_dir / 'backup-verified.json'
        marker.write_text(json.dumps({'commit': commit, 'archive': archive.name}) + '\n')
        print('Restored and verified both subscription formats')
        prune_archives(destination, remote_prefix, archive.name)


if __name__ == '__main__':
    import sys
    if sys.argv[1:2] == ['restore']:
        parser = argparse.ArgumentParser()
        parser.add_argument('archive', type=Path)
        parser.add_argument('directory', type=Path)
        args = parser.parse_args(sys.argv[2:])
        restore(args.archive, args.directory)
    else:
        main()
