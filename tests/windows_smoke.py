"""End-to-end check of Survivor.term on Windows, with no person at the keyboard.

1. Plays the game logic through a full run.
2. Runs the real coordinator loop with scripted keys: walk right into chunk
   1,0, wait for the real client window that opens to connect, then quit.
   Passes when one client connected and its process exited with code 0.

Used by .github/workflows/windows.yml. Run by hand: python tests/windows_smoke.py
"""
import contextlib
import importlib.util
import io
import os
import random
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "survivor_term", os.path.abspath(os.path.join(HERE, "..", "survivor_term.py")))
st = importlib.util.module_from_spec(spec)
spec.loader.exec_module(st)

# ---- 1. game logic ----
random.seed(7)
g = st.Game()
g.open = {(x, y) for x in range(st.GX) for y in range(st.GY)}
g.hp = g.maxhp = 999
picked = 0
for i in range(st.TPS * 200):
    if i % 20 == 0:
        g.key(random.choice("wasd "))
    if g.choices:
        g.key(random.choice("123"))
        picked += 1
    g.update(1.0 / st.TPS)
    for c in g.open:
        g.render(c)
assert g.over == "win", g.over
assert st.parse_keys(b"w\x1b[A\x1b[D 1\x03") == ["w", "w", "a", " ", "1", "\x03"]
print("logic: ok (kills %d, level %d, upgrades picked %d)" % (g.kills, g.level, picked))

if os.name != "nt":
    print("the coordinator/client part of this test is for Windows; skipping")
    sys.exit(0)

# ---- 2. coordinator and one real client window ----
print("real keyboard read with nothing typed:", repr(st.read_keys_local()))

start = time.time()
log, games, launched = [], [], []


class TestGame(st.Game):
    def __init__(self):
        super().__init__()
        self.hp = self.maxhp = 999
        games.append(self)


class RecordingPopen(subprocess.Popen):
    def __init__(self, args, *a, **kw):
        log.append("%5.1fs launch: %s" % (time.time() - start, args))
        super().__init__(args, *a, **kw)
        launched.append(self)


state = {"sent": False, "seen": None}


def scripted_keys():
    now = time.time() - start
    if not state["sent"]:
        state["sent"] = True
        return b"d"
    if state["seen"] is None and games and (1, 0) in games[0].open:
        state["seen"] = now
        log.append("%5.1fs the client for chunk 1,0 connected" % now)
    if state["seen"] is not None and now > state["seen"] + 2.0:
        return b"\x03"
    if now > 45:
        log.append("%5.1fs gave up waiting" % now)
        return b"\x03"
    return b""


st.Game = TestGame
st.subprocess.Popen = RecordingPopen
st.read_keys_local = scripted_keys

screen = io.StringIO()
with contextlib.redirect_stdout(screen):
    st.run_coordinator()
text = screen.getvalue()
summary = text[text.rfind("Survivor.term:"):]
print("\n".join(log))
print(summary)

ok = "clients connected: 1" in summary
for p in launched:
    try:
        code = p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        code = "still running"
        p.kill()
    direct = p.args[0] == sys.executable
    print("exit code %s%s: %s" % (code, " (client)" if direct else " (launcher)", p.args))
    if direct and code != 0:
        ok = False
print("frames drawn in the first window: %d" % text.count("\x1b[1;1H"))
sys.exit(0 if ok else 1)
