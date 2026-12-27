"""Gets the pinned Minecraft files from Mojang's servers into ROOT/mc and prepares them for Horizon in ROOT/resources.
    python -I pc-files.py ROOT SOURCE PREPARE [JDK]
SOURCE: a checkout of Horizon at the old build's commit; PREPARE: horizon-prepare; JDK: a JDK 25 folder (javac is needed)."""
import hashlib, json, subprocess, sys, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
root, source, prepare = (Path(a).resolve() for a in sys.argv[1:4])
lock = json.loads((source / 'research-lock.json').read_text(encoding='utf-8'))['minecraft']; version = lock['version']
mc, out = root / 'mc', root / 'resources' / version
def get(url, path, sha1):
    if path.exists() and hashlib.sha1(path.read_bytes()).hexdigest() == sha1: return path
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(4):
        try:
            data = urllib.request.urlopen(url, timeout=60).read()
            if hashlib.sha1(data).hexdigest() == sha1: break
        except OSError:
            if attempt == 3: raise
    else: raise SystemExit(f'wrong checksum: {url}')
    path.write_bytes(data); return path
listing = json.load(urllib.request.urlopen('https://piston-meta.mojang.com/mc/game/version_manifest_v2.json', timeout=60))
entry = next(v for v in listing['versions'] if v['id'] == version)
meta = json.loads(get(entry['url'], mc / f'versions/{version}/{version}.json', entry['sha1']).read_text(encoding='utf-8'))
d, a = meta['downloads'], meta['assetIndex']
index = json.loads(get(a['url'], mc / f"assets/indexes/{a['id']}.json", a['sha1']).read_text(encoding='utf-8'))
jobs = [(d['client']['url'], mc / f'versions/{version}/{version}.jar', d['client']['sha1']), (d['server']['url'], mc / 'server.jar', d['server']['sha1'])]
jobs += [(l['downloads']['artifact']['url'], mc / 'libraries' / l['downloads']['artifact']['path'], l['downloads']['artifact']['sha1'])
         for l in meta['libraries'] if 'artifact' in l.get('downloads', {})]
jobs += [(f"https://resources.download.minecraft.net/{h[:2]}/{h}", mc / f'assets/objects/{h[:2]}/{h}', h) for h in {o['hash'] for o in index['objects'].values()}]
print(f'{len(jobs)} files of Minecraft {version}', flush=True)
with ThreadPoolExecutor(16) as pool: list(pool.map(lambda j: get(*j), jobs))
print('preparing', flush=True)
command = [prepare, '--prepare', '--root', source, '--minecraft-dir', mc, '--server-jar', mc / 'server.jar', '--output', out]
if len(sys.argv) > 4: command += ['--java-home', Path(sys.argv[4]).resolve()]
code = subprocess.run([str(c) for c in command]).returncode
print('ready:' if code == 0 else 'FAILED:', out); sys.exit(code)
