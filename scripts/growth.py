#!/usr/bin/env python3
"""Render the README growth charts from commits on the main branch."""

import argparse
from datetime import datetime, timezone
import io
import json
import math
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True)


def history(path, count, pending_timestamp):
    points = []
    commits = git('log', '--first-parent', '--reverse', '--format=%H %ct', 'HEAD', '--', path)
    revisions = [line.split() for line in commits.splitlines()]
    requests = ''.join(f'{rev}:{path}\n' for rev, _ in revisions)
    blobs = io.BytesIO(subprocess.check_output(['git', 'cat-file', '--batch'], cwd=ROOT,
                                               input=requests.encode()))
    for revision, timestamp in revisions:
        header = blobs.readline().split()
        if len(header) != 3 or header[1] != b'blob':
            raise ValueError(f'Missing {path} at {revision}')
        value = count(json.loads(blobs.read(int(header[2]))))
        if blobs.read(1) != b'\n':
            raise ValueError('Truncated Git batch')
        if not points or value != points[-1][1]:
            points.append((int(timestamp), value))
    if path == 'sources.json':
        # The first snapshot predates the community source configuration.
        first = int(git('log', '--first-parent', '--format=%ct', 'HEAD').splitlines()[-1])
        if not points or first < points[0][0]:
            points.insert(0, (first, 0))
    if pending_timestamp is not None:
        pending = count(json.loads((ROOT / path).read_text()))
        if pending != points[-1][1]:
            points.append((pending_timestamp, pending))
    return points


def render(title, points, start, end, interval, color):
    left, right, top, bottom = 88, 724, 86, 272
    values = [value for _, value in points]
    first, last = values[0], values[-1]
    low = int(min(values) // interval * interval)
    high = max(low + interval, int(math.ceil(max(values) / interval) * interval))
    # Keep the number of grid lines readable as the list grows.
    while (high - low) / interval > 5:
        interval *= 2
        low = min(values) // interval * interval
        high = math.ceil(max(values) / interval) * interval
    if high == low:
        high += interval

    def x(timestamp):
        return left + (timestamp - start) / max(1, end - start) * (right - left)

    def y(value):
        return bottom - (value - low) / (high - low) * (bottom - top)

    def date(timestamp):
        return datetime.fromtimestamp(timestamp, timezone.utc)

    # A step represents the published count between consecutive commits.
    days = (end - start) / 86400
    date_format = '%b %Y' if days >= 365 else '%b %d'
    ticks = range(2 if days < 14 else 5)
    dates = [date(start + (end - start) * index / (len(ticks) - 1)) for index in ticks]
    if dates[0].strftime(date_format) == dates[-1].strftime(date_format):
        dates = dates[:1]
    opening_x = x(max(start, points[0][0]))
    line = f'M{opening_x:.2f} {y(first):.2f}'
    marks = []
    for timestamp, value in points[1:]:
        line += f' H{x(timestamp):.2f} V{y(value):.2f}'
    line += f' H{right}'
    for timestamp, value in points:
        if timestamp < start:
            continue
        marks.append(f'<circle cx="{x(timestamp):.2f}" cy="{y(value):.2f}" r="2.5">'
                     f'<title>{date(timestamp):%Y-%m-%d %H:%M UTC} · {value:,}</title></circle>')

    grid = []
    for value in range(low, high + 1, interval):
        grid.append(f'<path d="M{left} {y(value):.2f}H{right}" stroke="#273b43"/>')
        grid.append(f'<text x="{left - 12}" y="{y(value) + 4:.2f}" text-anchor="end">{value:,}</text>')
    for index, day in enumerate(dates):
        position = left + (right - left) * index / max(1, len(dates) - 1)
        label = day.strftime(date_format).replace(' 0', ' ')
        grid.append(f'<text x="{position:.2f}" y="300" text-anchor="middle">{label}</text>')

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="760" height="324" viewBox="0 0 760 324" role="img" aria-labelledby="title description">
<title id="title">{title} over time</title>
<desc id="description">From {first:,} on {date(start):%Y-%m-%d} to {last:,} on {date(end):%Y-%m-%d}. Each dot marks a commit where the count changed.</desc>
<defs><linearGradient id="area" x2="0%" y2="100%">
  <stop stop-color="{color}" stop-opacity="0.28"/>
  <stop offset="1" stop-color="{color}" stop-opacity="0.03"/>
</linearGradient></defs>
<rect width="760" height="324" rx="18" fill="#111d23"/>
<g font-family="ui-monospace, Menlo, Consolas, monospace">
  <text x="32" y="47" fill="#e8f2f3" font-size="22" font-weight="700">{title}</text>
  <text x="724" y="48" text-anchor="end" fill="{color}" font-size="25" font-weight="700">{last:,}</text>
  <g fill="#b3c5cc" font-size="14">
    {''.join(grid)}
  </g>
</g>
<path d="{line} V{bottom} H{opening_x:.2f} Z" fill="url(#area)"/>
<path d="{line}" fill="none" stroke="{color}" stroke-width="2.5" stroke-linejoin="round"/>
<g fill="{color}">{''.join(marks)}</g>
</svg>
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pending-timestamp', type=int, help='Unix timestamp of the upcoming feed commit')
    args = parser.parse_args()
    blocks = history('manifest.json', lambda manifest: manifest['entries'], args.pending_timestamp)
    sources = history('sources.json', len, args.pending_timestamp)
    block_end = int(git('log', '-1', '--first-parent', '--format=%ct', 'HEAD', '--', 'manifest.json'))
    if args.pending_timestamp is not None and (ROOT / 'manifest.json').read_text() != git('show', 'HEAD:manifest.json'):
        block_end = args.pending_timestamp
    block_start = max(blocks[0][0], block_end - 14 * 86400)
    # Keep the preceding snapshot to show the count in effect at the cutoff.
    first_in_window = next((i for i, (stamp, _) in enumerate(blocks) if stamp >= block_start), len(blocks))
    recent_blocks = blocks[max(0, first_in_window - 1):]
    images = ROOT / 'docs/images'
    (images / 'block-growth.svg').write_text(
        render('Unique blocks', recent_blocks, block_start, block_end, 500, '#79dfb6'))
    (images / 'source-growth.svg').write_text(
        render('Active sources', sources, sources[0][0], max(block_end, sources[-1][0]), 10, '#a9bdff'))


if __name__ == '__main__':
    main()
