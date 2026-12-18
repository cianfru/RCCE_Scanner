"""Cache Hyperliquid's published token SVGs. Run manually, never during scans."""
import concurrent.futures
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import quote
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'frontend/public/token-logos'
BASE = os.environ.get('REFLEX_API', 'https://rccescanner-production.up.railway.app')
INFO = 'https://api.hyperliquid.xyz/info'
# Spot tokens whose artwork Hyperliquid keeps under another token's name (checked by hand on
# 18 December 2026): ONEAR is NEAR ("NEAR Protocol"), XAUT0 is Tether Gold (XAUT) on USDT0.
ALIASES = {'ONEAR': 'NEAR', 'XAUT0': 'XAUT'}
# Embedded raster images are allowed (an SVG shown through <img> runs nothing); embedded SVG is not.
RASTER = ('data:image/png', 'data:image/jpeg', 'data:image/webp', 'data:image/gif')
MAX_BYTES = 262144
TOO_LARGE = {}          # market symbol -> artwork name, for scripts/rasterize_logos.mjs


def safe_href(value):
    """Fragment and relative links (inert in an <img>) and embedded raster images; no scheme, no //host."""
    v = value.strip()
    return v.startswith(('#',) + RASTER) or not (v.startswith('//') or re.match(r'[A-Za-z][A-Za-z0-9+.-]*:', v))


def candidates(market, unit):
    """The artwork names to try, in order. Exact native names only; no lowercasing or guessing."""
    if market['kind'] == 'perpetual':
        name = market['coin']
        # A "k" market (kPEPE: per 1,000 tokens) has no artwork of its own; the token's is used.
        return [name] + ([name[1:]] if re.fullmatch(r'k[A-Z0-9]+', name) else [])
    base = market['base']
    names = [base, f'{base}_spot']             # Hyperliquid keeps most spot tokens' artwork at NAME_spot.svg
    if base in unit:                           # Unit's tokens (UBTC, "Unit Bitcoin") show the underlying's artwork
        names.append(base[1:])
    if base in ALIASES:
        names += [ALIASES[base], f'{ALIASES[base]}_spot']
    return names


def fetch(market, unit=frozenset()):
    for name in candidates(market, unit):
        got = fetch_svg(market, name)
        if got:
            return got
    return None


def info(body):
    req = Request(INFO, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    with urlopen(req, timeout=30) as response:
        return json.load(response)


def universe():
    """Reflex's markets. The API needs a login once the access code is on: REFLEX_ACCESS_CODE in the
    environment is exchanged for a token first."""
    headers = {}
    code = os.environ.get('REFLEX_ACCESS_CODE')
    if code:
        req = Request(f'{BASE}/api/auth/login', data=json.dumps({'code': code}).encode(),
                      headers={'Content-Type': 'application/json'})
        with urlopen(req, timeout=30) as response:
            token = json.load(response).get('token')
        if token:
            headers['Authorization'] = f'Bearer {token}'
    with urlopen(Request(f'{BASE}/api/universe', headers=headers), timeout=30) as response:
        return json.load(response)['markets']


def fetch_svg(market, name):
    source = f'https://app.hyperliquid.xyz/coins/{quote(name, safe="")}.svg'
    try:
        with urlopen(source, timeout=15) as response:
            if 'image/svg+xml' not in response.headers.get('Content-Type', ''):
                return None
            data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            TOO_LARGE.setdefault(market['symbol'], name)
            return None
        root = ET.fromstring(data)
        if root.tag.rsplit('}', 1)[-1] != 'svg':
            return None
        for element in root.iter():
            if element.tag.rsplit('}', 1)[-1].lower() in ('script', 'foreignobject'):
                return None
            for key, value in element.attrib.items():
                if key.lower().startswith('on') or ('href' in key.lower() and not safe_href(value)):
                    return None
        filename = hashlib.sha256(data).hexdigest()[:16] + '.svg'
        (OUT / filename).write_bytes(data)
        return market['symbol'], {'src': '/token-logos/' + filename, 'source': source}
    except Exception:
        return None


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    markets = [m for m in universe() if not m.get('exclusion_reason')]
    unit = frozenset(t['name'] for t in info({'type': 'spotMeta'})['tokens']
                     if str(t.get('fullName') or '').startswith('Unit ') and len(t['name']) > 1)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        found = dict(item for item in pool.map(lambda m: fetch(m, unit), markets) if item)
    # Merged into what is kept: a market that drops out for a while (low volume) keeps its artwork.
    path = ROOT / 'frontend/src/data/tokenLogos.json'
    manifest = {**json.loads(path.read_text()), **found} if path.exists() else found
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    missing = sorted(m['symbol'] for m in markets if m['symbol'] not in manifest)
    print(f'{len(markets) - len(missing)}/{len(markets)} active markets have verified Hyperliquid SVGs; '
          f'monograms for {", ".join(missing) or "none"}.')
    large = {k: v for k, v in TOO_LARGE.items() if k in missing}
    if large:
        print('Too large to ship as SVG; make PNGs with: node scripts/rasterize_logos.mjs '
              + ' '.join(f'{k}={v}' for k, v in sorted(large.items())))


def main_xyz():
    """The TradFi (xyz builder dex) markets' SVGs, keyed by Hyperliquid's coin name ("xyz:NVDA"),
    for the Portfolio page. The universe comes from Hyperliquid's public info endpoint."""
    OUT.mkdir(parents=True, exist_ok=True)
    names = [u['name'] for u in info({'type': 'meta', 'dex': 'xyz'})['universe'] if not u.get('isDelisted')]
    markets = [{'symbol': name, 'kind': 'perpetual', 'coin': name} for name in names]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        found = {k: v['src'] for k, v in (item for item in pool.map(lambda m: fetch_svg(m, m['coin']), markets) if item)}
    path = ROOT / 'frontend/src/data/xyzLogos.json'
    manifest = {**json.loads(path.read_text()), **found} if path.exists() else found
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    missing = [n for n in names if n not in manifest]
    print(f'{len(names) - len(missing)}/{len(names)} xyz markets have verified Hyperliquid SVGs; '
          f'monograms for {len(missing)}.')


if __name__ == '__main__':
    import sys
    main_xyz() if sys.argv[1:] == ['--xyz'] else main()
