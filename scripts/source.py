"""Preview a candidate against the local checksum-verified feed without updating it."""
import argparse
import json

import aggregate


def preview(url):
    aggregate.validate_sources([url])
    current = {row['k'] for row in aggregate.load_published(aggregate.ROOT)}
    rows = aggregate.fetch(url)
    keys = {row['k'] for row in rows}
    return {'submitted': len(rows), 'duplicates': len(rows) - len(keys),
            'already_known': len(keys & current), 'new': len(keys - current),
            'projected_total': len(current | keys)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['preview'])
    parser.add_argument('url')
    print(json.dumps(preview(parser.parse_args().url), indent=2))
