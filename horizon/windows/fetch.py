# Downloads the player's own copy of the game's files to a folder outside the checkout.
import concurrent.futures as cf, hashlib, json, pathlib, sys, urllib.request
SYSTEM = "windows" if sys.platform == "win32" else "linux"
out, version = pathlib.Path(sys.argv[1]), sys.argv[2]
def get(url, path=None, sha1=None):
    for attempt in range(4):
        try:
            data = urllib.request.urlopen(url, timeout=60).read()
            if sha1 and hashlib.sha1(data).hexdigest() != sha1: raise ValueError("sha1 of " + url)
            break
        except Exception:
            if attempt == 3: raise
    if path:
        path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)
    return data
manifest = json.loads(get("https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"))
entry = next(v for v in manifest["versions"] if v["id"] == version)
folder = out / "versions" / version
info = json.loads(get(entry["url"], folder / f"{version}.json", entry["sha1"]))
d = info["downloads"]
jobs = [(d["client"]["url"], folder / f"{version}.jar", d["client"]["sha1"]),
        (d["server"]["url"], out / "server.jar", d["server"]["sha1"]),
        (info["assetIndex"]["url"], out / "assets/indexes" / (info["assetIndex"]["id"] + ".json"), info["assetIndex"]["sha1"])]
def wanted(lib):
    ok = not lib.get("rules")
    for r in lib.get("rules", []):
        if r.get("os", {}).get("name", SYSTEM) == SYSTEM and "arch" not in r.get("os", {}): ok = r["action"] == "allow"
    return ok
for lib in info["libraries"]:
    a = lib.get("downloads", {}).get("artifact")
    if a and wanted(lib): jobs.append((a["url"], out / "libraries" / a["path"], a["sha1"]))
with cf.ThreadPoolExecutor(8) as pool: list(pool.map(lambda j: get(*j), jobs))
print("downloaded", len(jobs), "files")
