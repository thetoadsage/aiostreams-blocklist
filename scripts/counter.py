"""Render the published entry count as a self-contained split-flap SVG."""

PATH = 'docs/images/block-count.svg'


def render(entries):
    count = f'{entries:,}'
    tiles = []
    x = 18
    for character in count:
        if character == ',':
            tiles.append(f'<text class="comma" x="{x + 5}" y="87" font-size="24">,</text>')
            x += 17
            continue
        tiles.append(f'''<g transform="translate({x} 36)">
  <rect width="43" height="55" rx="6" fill="#0c1a20"/>
  <g class="flap" style="animation-delay:{len(tiles) * 55}ms">
    <rect x=".5" y=".5" width="42" height="54" rx="6" fill="url(#tile)" stroke="#31454e"/>
    <text class="digit" x="21.5" y="41">{character}</text>
    <path d="M1 27.5h41" stroke="#101c22" stroke-opacity=".78"/>
    <path d="M3 26v4m37-4v4" stroke="#779099" stroke-linecap="round"/>
  </g>
</g>''')
        x += 49

    width = max(x + 12, 146)
    digits = '\n'.join(tiles)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="107" viewBox="0 0 {width} 107" role="img" aria-labelledby="title">
<title id="title">{count} unique blocks</title>
<defs>
  <linearGradient id="tile" x2="0%" y2="100%">
    <stop offset="50%" stop-color="#24363f"/>
    <stop offset="50%" stop-color="#1b2b33"/>
  </linearGradient>
</defs>
<style>
  @media (prefers-reduced-motion: no-preference) {{
    .flap {{ transform-box: fill-box; transform-origin: center; animation: flip 420ms ease-in-out; }}
    @keyframes flip {{
      0%, 100% {{ transform: scaleY(1); }}
      48% {{ transform: scaleY(.08); }}
    }}
  }}
</style>
<rect x=".5" y=".5" width="{width - 1}" height="106" rx="13" fill="#142229" stroke="#405660"/>
<text x="18" y="23" fill="#c1d5dc" font-family="monospace" font-size="11" font-weight="700" letter-spacing="2">UNIQUE BLOCKS</text>
<g fill="#e0ff9b" font-family="monospace" font-size="38" font-weight="700" text-anchor="middle">
{digits}
</g>
</svg>
'''
