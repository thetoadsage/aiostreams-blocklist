#!/usr/bin/env python3
"""Render the README growth charts from commits on the main branch."""

import argparse
from datetime import datetime, timezone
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
    for commit in commits.splitlines():
        revision, timestamp = commit.split()
        value = count(json.loads(git('show', f'{revision}:{path}')))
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


def render(title, points, start, end, interval, accent, dark_accent):
    left, right, top, bottom = 84, 638, 81, 224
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

    days = (end - start) / 86400
    date_format = '%b %Y' if days >= 365 else '%b %d'
    ticks = range(2 if days < 14 else 5)
    dates = [date(start + (end - start) * index / (len(ticks) - 1)) for index in ticks]
    if dates[0].strftime(date_format) == dates[-1].strftime(date_format):
        dates = dates[:1]
    positions = [(x(timestamp), y(value)) for timestamp, value in points]
    first_x, first_y = positions[0]
    line = f'M{first_x:.2f} {first_y:.2f}'
    # Horizontal tangents keep the curves within the measured range of each pair.
    for (x0, y0), (x1, y1) in zip(positions, positions[1:]):
        if x1 - x0 < 1:
            line += f' L{x1:.2f} {y1:.2f}'
            continue
        third = (x1 - x0) / 3
        line += f' C{x0 + third:.2f} {y0:.2f} {x1 - third:.2f} {y1:.2f} {x1:.2f} {y1:.2f}'
    line += f' H{right}'
    marks = []
    for (timestamp, value), (cx, cy) in zip(points, positions):
        marks.append(f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="1.25">'
                     f'<title>{date(timestamp):%Y-%m-%d %H:%M UTC} · {value:,}</title></circle>')

    grid = []
    for value in range(low, high + 1, interval):
        grid.append(f'<path class="rule" d="M{left} {y(value):.2f}H{right}"/>')
        grid.append(f'<text x="{left - 12}" y="{y(value) + 4:.2f}" text-anchor="end">{value:,}</text>')
    for index, day in enumerate(dates):
        position = left + (right - left) * index / max(1, len(dates) - 1)
        label = day.strftime(date_format).replace(' 0', ' ')
        grid.append(f'<text x="{position:.2f}" y="251" text-anchor="middle">{label}</text>')

    endpoint = y(last)
    year = date(start).strftime('%Y')
    if year != date(end).strftime('%Y'):
        year += f'–{date(end):%Y}'

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="760" height="270" viewBox="0 0 760 270" role="img" aria-labelledby="title description">
<title id="title">{title} over time</title>
<desc id="description">From {first:,} on {date(start):%Y-%m-%d} to {last:,} on {date(end):%Y-%m-%d}. Each dot marks a commit where the count changed.</desc>
<style>
  .paper {{ fill:#faf8f3; }} .ink {{ fill:#292720; }} .muted {{ fill:#625d52; }}
  .rule {{ fill:none; stroke:#dfd9cd; }} .series {{ fill:{accent}; }} .trend {{ stroke:{accent}; }}
  @media (prefers-color-scheme: dark) {{
    .paper {{ fill:#22211e; }} .ink {{ fill:#f3eee3; }} .muted {{ fill:#c6bbab; }}
    .rule {{ stroke:#49443a; }} .series {{ fill:{dark_accent}; }} .trend {{ stroke:{dark_accent}; }}
  }}
</style>
<rect class="paper" width="760" height="270"/>
<path class="rule" d="M24 58H736"/>
<text class="ink" x="24" y="40" font-family="Georgia, Times New Roman, serif" font-size="31">{title}</text>
<g font-family="system-ui, Arial, sans-serif" font-variant-numeric="tabular-nums">
  <text class="muted" x="736" y="40" text-anchor="end" font-size="16">{year}</text>
  <g class="muted" font-size="17">{''.join(grid)}</g>
  <path class="series" d="{line} V{bottom} H{first_x:.2f} Z" opacity="0.09"/>
  <path class="trend" d="{line}" fill="none" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
  <g class="series">{''.join(marks)}</g>
  <circle class="paper trend" cx="{right}" cy="{endpoint:.2f}" r="4" stroke-width="2"/>
  <text class="series" x="{right + 13}" y="{endpoint + 7:.2f}" font-size="20" font-weight="700">{last:,}</text>
</g>
</svg>
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pending-timestamp', type=int, help='Unix timestamp of the upcoming feed commit')
    args = parser.parse_args()
    blocks = history('manifest.json', lambda manifest: manifest['entries'], args.pending_timestamp)
    sources = history('sources.json', len, args.pending_timestamp)
    timestamps = [timestamp for timestamp, _ in blocks + sources]
    start, end = min(timestamps), max(timestamps)
    images = ROOT / 'docs/images'
    (images / 'block-growth.svg').write_text(render('Unique blocks', blocks, start, end, 5_000, '#285b70', '#a0cadd'))
    (images / 'source-growth.svg').write_text(render('Active sources', sources, start, end, 10, '#97452f', '#ecad94'))


if __name__ == '__main__':
    main()
