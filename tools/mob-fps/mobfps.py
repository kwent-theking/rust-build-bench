"""Real FPS of two Horizon builds in a singleplayer world full of mobs. Everything it writes stays under ROOT.
    python -I mobfps.py ROOT RESOURCES [--gpu nvidia|intel|any] [--rounds 3] [--size 1920x1080] [--scenes farm5000,nether2600]
ROOT holds before/ and after/ (horizon-client, horizon-ctl), world/ and cams.json. No window, no sound."""
import argparse, json, os, re, shutil, statistics, subprocess, sys, threading, time
from pathlib import Path
a = argparse.ArgumentParser(); a.add_argument('root'); a.add_argument('resources'); a.add_argument('--gpu', default='nvidia')
a.add_argument('--rounds', type=int, default=3); a.add_argument('--size', default='1920x1080'); a.add_argument('--scenes', default='farm5000,nether2600')
a = a.parse_args(); ROOT, RES = Path(a.root).resolve(), Path(a.resources).resolve(); EXE = '.exe' if os.name == 'nt' else ''
CAMS = json.loads((ROOT / 'cams.json').read_text()); OUT = ROOT / 'fps'; OUT.mkdir(exist_ok=True)
MOBS = {'farm5000': 5000, 'nether2600': 2600}; SETTLE = {'farm5000': 20, 'nether2600': 15}

def run(build, scene, tag):
    d = ROOT / 'run'; shutil.rmtree(d, ignore_errors=True); g = d / 'game'; (g / 'saves').mkdir(parents=True)
    shutil.copytree(ROOT / 'world', g / 'saves' / 'w')
    env = dict(os.environ, HORIZON_NO_AUDIO='1', HORIZON_LAUNCHER_NO_SELF_UPDATE='1')
    for k in ('HORIZON_HOME', 'HORIZON_LAUNCHER_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME'):
        (d / k.lower()).mkdir(); env[k] = str(d / k.lower())
    if a.gpu != 'any': env.update(HORIZON_GRAPHICS_API='vulkan', VK_LOADER_DRIVERS_DISABLE='*nv*' if a.gpu == 'intel' else '*igvk*,*intel*')
    (g / 'options.txt').write_text('renderDistance:12\nsimulationDistance:12\nmaxFps:260\nenableVsync:false\ntutorialStep:none\nonboardAccessibility:false\n'
                                   'pauseOnLostFocus:false\nentityDistanceScaling:5.0\nmipmapLevels:4\nguiScale:2\n')
    ctl, sock, flags = str(ROOT / build / f'horizon-ctl{EXE}'), str(d / 'c.sock'), 0x08000000 if os.name == 'nt' else 0
    def start(*words): return subprocess.Popen([ctl, '--socket', sock, *map(str, words)], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8', creationflags=flags)
    def call(*words, timeout=120):
        p = start(*words)
        try: text = p.communicate(timeout=timeout)[0]
        except subprocess.TimeoutExpired: p.kill(); p.communicate(); return {}
        try: return json.loads(text)
        except ValueError: return {'text': text}
    def until(what, test, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if test(): return
            time.sleep(.3)
        raise RuntimeError(f'waited too long for: {what}; ' + str(call('status'))[:600])
    def tick():
        r = call('command', 'tick query'); t = json.dumps(r)
        m = re.search(r'[Aa]verage[^0-9]*([\d.]+)', t); return float(m[1]) if m else None
    def gametime():
        t0 = time.monotonic(); r = json.dumps(call('command', 'time query gametime')); m = re.search(r'(\d+)[^\d]*$', re.sub(r'"ok".*', '', r)); return (t0 + time.monotonic()) / 2, int(m[1]) if m else None
    w, h = a.size.split('x'); pid = None
    try:
        r = call('launch', '--game', ROOT / build / f'horizon-client{EXE}', '--offscreen', '--width', w, '--height', h, '--render-distance', 12, '--resources', RES, '--game-dir', g, timeout=300)
        pid = r.get('pid')
        if not pid: raise RuntimeError(f'did not start: {r}')
        until('title', lambda: call('status').get('screen') == 'title', 240)
        card = call('status')['renderer']['gpu']
        if a.gpu != 'any' and a.gpu not in card.lower(): raise RuntimeError(f'wrong graphics chip: {card}')
        call('open', 'w'); until('world', lambda: (s := call('status')).get('player') and s.get('pending_chunks') == 0 and s.get('chunks', 0) > 300, 240)
        call('camera', 'pose', *CAMS[scene][0]['keys'][0][1:6], '--fov', CAMS[scene][0]['keys'][0][6])
        first = call('command', f'function farm:{scene}'); time.sleep(SETTLE[scene])
        shots, g0 = [], gametime()
        for shot in CAMS[scene]:
            call('camera-path', 'clear')
            for k in shot['keys']: call('camera-path', 'add', *k[:6], '--fov', k[6])
            play = start('camera-path', 'play'); b = call('bench', shot['seconds'], 'raw', timeout=shot['seconds'] + 60); play.communicate(timeout=60)
            f = b['frame_ms']; per, at = [0] * shot['seconds'], 0.0
            for ms in f:
                at += ms
                if at / 1000 < len(per): per[int(at / 1000)] += 1
            shots.append(dict(shot=shot['name'], fps_each_second=per, fps=round(1000 * len(f) / sum(f), 1), frame_ms=f, cpu_ms=b.get('cpu_ms'), gpu_ms=b.get('gpu_ms')))
        mspt, g1 = tick(), gametime()
        tps = round((g1[1] - g0[1]) / (g1[0] - g0[0]), 2) if g0[1] is not None and g1[1] is not None else None
        call('screenshot', OUT / f'{scene}-{build}-{tag}.png'); time.sleep(2)
        count = call('command', 'execute if entity @e[type=!player]'); s = call('status')
        allf = [x for q in shots for x in q['frame_ms']]; allf.sort()
        row = dict(build=build, scene=scene, round=tag, gpu=card, size=a.size, fps=round(1000 * len(allf) / sum(allf), 1), p99_ms=round(allf[int(.99 * (len(allf) - 1))], 2), tps=tps, mspt=mspt, count=json.dumps(count)[:200], first=json.dumps(first)[:200])
        (OUT / f'{scene}-{build}-{tag}.json').write_text(json.dumps(dict(row, shots=shots, renderer=s.get('renderer'))))
        print({k: row[k] for k in ('scene', 'build', 'round', 'fps', 'p99_ms', 'tps', 'mspt', 'count')}, flush=True); return row
    finally:
        call('quit', timeout=20)
        if pid: stop(pid)
        for _ in range(20):
            shutil.rmtree(d, ignore_errors=True)
            if not d.exists(): break
            time.sleep(1)

def stop(pid):
    """Waits for the game this script started, then ends that one process if it hangs."""
    for _ in range(40):
        if os.name == 'nt': alive = str(pid) in subprocess.run(['tasklist', '/FI', f'PID eq {pid}', '/NH'], capture_output=True, text=True).stdout
        else: alive = os.path.exists(f'/proc/{pid}') and 'Z' not in open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1][:3]
        if not alive: return
        time.sleep(.5)
    subprocess.run(['taskkill', '/F', '/PID', str(pid)] if os.name == 'nt' else ['kill', '-9', str(pid)])

rows = []
for scene in a.scenes.split(','):
    if a.rounds > 1: run('before', scene, 'warmup')
    for i in range(1, a.rounds + 1):
        for build in (('before', 'after') if i % 2 else ('after', 'before')): rows.append(run(build, scene, i))
for scene in a.scenes.split(','):
    for build in ('before', 'after'):
        q = [r for r in rows if r['scene'] == scene and r['build'] == build]
        print(scene, build, 'middle FPS', statistics.median(r['fps'] for r in q), 'all', [r['fps'] for r in q], 'TPS', [r['tps'] for r in q], 'ms a tick', [r['mspt'] for r in q])
(ROOT / 'fps-summary.json').write_text(json.dumps(rows, indent=1)); print('done')
