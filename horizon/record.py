"""Record how Horizon runs, for a build that uses the recording. Needs programs built with `release.py --record FOLDER`.

    xvfb-run -a -s "-screen 0 1280x720x24" python record.py PROJECT PROGRAMS --raw FOLDER --out play.profdata

PROGRAMS is the folder with the recording programs, FOLDER the one that was given to --record. PROJECT is the checkout of
Horizon that they were built from, with the game's files prepared in it (horizon-prepare --prepare): they are the
player's own and never belong in a repository. It plays about two minutes in new worlds, all in temporary folders:

1. a server makes 2,025 chunks, in two worlds;
2. the game flies over a village, a forest and mountains, drawn in software when there is no graphics card.

The game writes its recording when it ends in the normal way, so nothing is recorded by a game that is killed.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

SEEDS = ("424242", "-77001234")
FLIGHTS = "village,forest,mountain"
FLIGHT_SEED = "987654"
SIDE = 45  # chunks
READY, MADE = re.compile(r"\bDone \("), re.compile(r"Done\. Pregenerating")
SERVER_LIMIT = 600  # seconds


def make_chunks(server: Path, resources: Path, folder: Path, env: dict[str, str], port: int, seed: str) -> None:
    """Let a server make SIDE x SIDE chunks of a new world, and stop it in the normal way."""
    (folder / "eula.txt").write_text("eula=true\n", encoding="utf-8")
    properties = folder / "server.properties"
    properties.write_text(f"server-port={port}\nserver-ip=127.0.0.1\nlevel-seed={seed}\nonline-mode=false\n", encoding="utf-8")
    subprocess.run([server, "--dir", folder, "import", properties], check=True, capture_output=True, env=env)
    config = folder / "server.toml"
    text = config.read_text(encoding="utf-8")
    for old, new in (("[properties]", "[properties]\nhorizon-pregen = true"), ('resources = ""', f"resources = {json.dumps(str(resources))}"),
                     ('bind = "127.0.0.1:8130"', 'bind = ""')):
        if old not in text:
            raise SystemExit(f"server.toml has no {old}: Horizon changed, and this script must follow")
        text = text.replace(old, new, 1)
    config.write_text(text, encoding="utf-8")
    process = subprocess.Popen([server, "--dir", folder, "run"], cwd=folder, env=env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    timer = threading.Timer(SERVER_LIMIT, process.kill)
    timer.start()
    made, last = False, []
    try:
        for line in process.stdout:
            last = [*last[-20:], line]
            command = None
            if READY.search(line):
                command = f"pregen start {SIDE * 8 - 8} square 0 0"
            elif MADE.search(line):
                made, command = True, "stop"
            if command:
                process.stdin.write(command + "\n")
                process.stdin.flush()
        status = process.wait()
    finally:
        timer.cancel()
        process.kill()
        process.stdin.close()
        process.stdout.close()
        process.wait()
    if status or not made:
        raise SystemExit(f"the server did not finish its chunks (exit code {status}):\n{''.join(last)}")


def merge(project: Path, raw: Path, out: Path) -> None:
    """One recording out of all that the programs wrote, by the tool of the compiler that built them."""
    version = (project / "tools/ci/rust-version").read_text(encoding="utf-8").strip()
    root = subprocess.run(["rustc", f"+{version}", "--print", "sysroot"], check=True, capture_output=True, text=True).stdout.strip()
    tool = next(Path(root).glob("lib/rustlib/*/bin/llvm-profdata"), None)
    if not tool:
        raise SystemExit(f"llvm-profdata is missing: rustup component add llvm-tools --toolchain {version}")
    subprocess.run([tool, "merge", "-o", out, *sorted(raw.glob("*.profraw"))], check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project", type=Path, help="the checkout of Horizon")
    parser.add_argument("programs", type=Path, help="the folder with the recording programs")
    parser.add_argument("--raw", type=Path, required=True, help="where those programs write, as given to --record")
    parser.add_argument("--out", type=Path, required=True, help="the recording to write")
    args = parser.parse_args()
    project, programs, raw = args.project.resolve(), args.programs.resolve(), args.raw.resolve()
    if any(raw.glob("*.profraw")):
        parser.error(f"{raw} holds an earlier recording: move it away first, or the two get mixed")

    sys.path.insert(0, str(project / "tools"))
    import graphics_bench  # Horizon's own: how to start the game, and the flights
    import lab
    with tempfile.TemporaryDirectory() as own:
        home = Path(own)
        # The server starts the game's program, which it looks for beside itself under the name that players know.
        (home / "bin").mkdir()
        for name, program in (("horizon-client", "horizon-official"), ("horizon-server", "horizon-server"), ("horizon-ctl", "horizon-ctl")):
            shutil.copy2(programs / program, home / "bin" / name)  # not a link: the server would look beside the target
        env = lab.game_env()  # no sound, and scratch folders in place of the player's
        for seed in SEEDS:
            folder = home / f"server{seed}"
            folder.mkdir()
            make_chunks(home / "bin/horizon-server", Path(lab.RESOURCES), folder, env, lab.free_port(), seed)
            print(f"recorded a server, world {seed}", flush=True)
        graphics_bench.SEED = FLIGHT_SEED
        folder = home / "game"
        folder.mkdir()
        options = argparse.Namespace(resources=str(lab.RESOURCES), offscreen=True, scenes=FLIGHTS, settle=2.0, seconds=8.0, label="record")
        graphics_bench.run_distance(options, home / "bin/horizon-ctl", env, folder, 8)
    if not any(raw.glob("*.profraw")):
        raise SystemExit(f"nothing was recorded in {raw}: were these programs built with release.py --record {raw}?")
    merge(project, raw, args.out)
    print(f"{args.out}: {args.out.stat().st_size >> 20} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
