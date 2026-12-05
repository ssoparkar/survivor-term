"""End-to-end check of Survivor.term on Windows, with no person at the keyboard.

1. Plays the game logic through a full run.
2. Runs the real coordinator loop with scripted keys: walk right into chunk
   1,0, wait for the real client window that opens to connect, then quit.
   walk down into 1,1, walk back up, then quit. After the first step the keys
   are real keystrokes typed into the client windows. Passes when both
   clients connected, every keystroke got through, and no client process is
   left running afterwards.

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


state = {"stage": 0, "since": None, "gave_up": False}
SHOT_DIR = os.environ.get("SURVIVOR_SHOTS")   # a folder for screenshots, when set

SHOT_PS = (
    "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
    "$b = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
    "$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; "
    "$g = [System.Drawing.Graphics]::FromImage($bmp); "
    "$g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size); "
    "$bmp.Save('%s'); \"screen $($b.Width)x$($b.Height)\"")


def powershell(command):
    r = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                       capture_output=True, text=True, timeout=60)
    return (r.stdout + r.stderr).strip()


def screenshot(name):
    if SHOT_DIR:
        os.makedirs(SHOT_DIR, exist_ok=True)
        path = os.path.join(SHOT_DIR, name)
        log.append("%5.1fs screenshot %s: %s" % (time.time() - start, name, powershell(SHOT_PS % path)))


def real_key(title, keys):
    """Type into a game window the way a person would: focus it, then send real keystrokes."""
    result = powershell(
        "$w = New-Object -ComObject WScript.Shell; $a = $w.AppActivate('%s'); "
        "Start-Sleep -Milliseconds 400; $w.SendKeys('%s'); \"focused=$a\"" % (title, keys))
    log.append("%5.1fs real keystroke %s typed into '%s': %s" % (time.time() - start, keys, title, result))


def scripted_keys():
    """Walk right into chunk 1,0, down into 1,1, back up into 1,0, then quit.

    Only the first key is fed straight to the coordinator (it has no window in
    this test). The rest are real keystrokes typed into the client windows:
    "s", the Up arrow, and Ctrl+C.
    """
    now = time.time() - start
    game = games[0] if games else None
    stage = state["stage"]
    if now > 70:
        log.append("%5.1fs gave up waiting at stage %d" % (now, stage))
        state["gave_up"] = True
        return b"\x03"
    if stage == 0:
        state["stage"] = 1
        return b"d"
    if game is None:
        return b""
    if state["since"] is None:
        reached = ((stage == 1 and (1, 0) in game.open) or (stage == 2 and (1, 1) in game.open)
                   or (stage == 3 and game.pchunk() == (1, 0)))
        if reached:
            state["since"] = now
            log.append("%5.1fs stage %d reached; player in chunk %s, open %s"
                       % (now, stage, game.pchunk(), sorted(game.open)))
        return b""
    if now < state["since"] + 2.5:
        return b""
    screenshot("%d-%s.png" % (stage, {1: "right", 2: "down", 3: "back-up"}[stage]))
    state["stage"], state["since"] = stage + 1, None
    title, keys = {1: ("Survivor.term [1,0]", "s"), 2: ("Survivor.term [1,1]", "{UP}"),
                   3: ("Survivor.term [1,0]", "^c")}[stage]
    real_key(title, keys)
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

ok = "clients connected: 2" in summary and not state["gave_up"]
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

time.sleep(3)
screenshot("4-after-quit.png")
print(log[-1] if SHOT_DIR else "no screenshots asked for")
left = powershell("@(Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*--client*' }).Count")
print("client processes still running after quit: %s" % left)
print("Windows Terminal processes still running: %s" % powershell("@(Get-Process WindowsTerminal -ErrorAction SilentlyContinue).Count"))
if left != "0":
    ok = False
sys.exit(0 if ok else 1)
