"""Explicit, isolated Coverr fetch and cache verification. Never publishes."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

import broll


def main():
    if not os.getenv('COVERR_API_KEY'):
        raise SystemExit('Set COVERR_API_KEY in this process first.')
    with tempfile.TemporaryDirectory() as folder:
        cache = Path(folder) / 'cache'
        args = ([dict(start=0, end=8)], [dict(word='money', start=1, end=2)], cache)
        for attempt in range(2):
            plan, status, _ = broll.prepare_broll_plan(
                *args, api_key='', pixabay_api_key='', coverr_api_key=(
                    '' if attempt else os.environ['COVERR_API_KEY']))
            if status != 'ready':
                raise SystemExit('Coverr fetch or offline cache failed. Check key and network.')
            path = Path(plan['clips'][0]['moments'][0]['path'])
            credits = json.loads((cache/'credits.json').read_text(encoding='utf-8'))
            assert any(c['file'] == path.name and c['provider'] == 'coverr'
                       and c['provider_id'] and c['licence'] for c in credits)
            subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-map', '0:v:0',
                            '-frames:v', '1', '-f', 'null', '-'], check=True)
            print('offline' if attempt else 'fetch', path.name, 'credits OK')


if __name__ == '__main__':
    main()
