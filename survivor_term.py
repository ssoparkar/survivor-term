#!/usr/bin/env python3
"""Survivor.term - a horde-survival game played across several terminal windows.

    python3 survivor_term.py                       coordinator (first window, chunk 0,0)
    python3 survivor_term.py --client PORT CX CY   thin client for one chunk (started by the coordinator)

Standard library only. The coordinator owns all state and runs the loop; each
client draws the frame it is sent and forwards its keypresses.
"""
import math
import os
import random
import select
import shlex
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

WIN = os.name == "nt"
if WIN:
    import msvcrt
else:
    import termios
    import tty

CW, CH = 40, 20            # chunk size in cells
GX, GY = 2, 2              # world size in chunks
W, H = CW * GX, CH * GY    # world size in cells
TPS = 15
WIN_COLS, WIN_ROWS = CW + 2, CH + 3   # border + status line
GAME_LEN = 180.0
BSPEED = 24.0
HEAD = {"w": (0, -1), "s": (0, 1), "a": (-1, 0), "d": (1, 0)}
ARROWS = {b"A": "w", b"B": "s", b"C": "d", b"D": "a"}
TITLE = "Survivor.term [%d,%d]"
UPGRADES = [("Fire rate +25%", "rate"), ("Bullet damage +1", "dmg"),
            ("Move speed +15%", "spd"), ("Extra projectile", "shot")]


# ---------------------------------------------------------------- terminal

def out(s):
    sys.stdout.write(s)
    sys.stdout.flush()


def enable_windows_ansi():
    """Windows: switch on ANSI escape handling for this console window."""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.GetStdHandle.restype = wintypes.HANDLE
        k32.GetStdHandle.argtypes = [wintypes.DWORD]
        k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = k32.GetStdHandle(0xFFFFFFF5)            # STD_OUTPUT_HANDLE, (DWORD)-11
        mode = wintypes.DWORD()
        if k32.GetConsoleMode(handle, ctypes.byref(mode)):
            k32.SetConsoleMode(handle, mode.value | 0x0004)   # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except (AttributeError, OSError):
        os.system("")   # the older trick with the same effect


def _user32():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, wintypes.BOOL]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    return user32, ctypes, wintypes


def win_place(cx, cy):
    """Windows: find this window by its title and move it to its tile of the grid.

    Works for Windows Terminal and for a classic console window, whatever the
    font or display scaling, because it measures the window it finds. The grid
    is centred in the desktop's work area; on a screen too small for it the
    windows are kept fully on screen and overlap instead. Placement is
    cosmetic, so a window that cannot be found or moved is left where it is.
    """
    try:
        user32, ctypes, wintypes = _user32()
        user32.SetProcessDPIAware()
        hwnd = None
        for _ in range(20):
            hwnd = user32.FindWindowW(None, TITLE % (cx, cy))
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            return
        time.sleep(0.3)   # let the resize to 42x23 cells land before measuring
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return
        wd, ht = rect.right - rect.left, rect.bottom - rect.top
        work = wintypes.RECT()
        if not user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0):   # SPI_GETWORKAREA
            work.left, work.top = 0, 0
            work.right, work.bottom = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        x = work.left + (work.right - work.left - GX * wd) // 2 + cx * wd
        y = work.top + (work.bottom - work.top - GY * ht) // 2 + cy * ht
        x = max(work.left, min(x, work.right - wd))
        y = max(work.top, min(y, work.bottom - ht))
        user32.MoveWindow(hwnd, x, y, wd, ht, True)
    except (AttributeError, OSError):
        return


def win_raise(cx, cy):
    """Windows: put this chunk's window above the others without taking keyboard focus.

    Called when the player walks into the chunk, so that on a screen where the
    windows overlap the one being played in is never hidden.
    """
    try:
        user32, _, _ = _user32()
        hwnd = user32.FindWindowW(None, TITLE % (cx, cy))
        if hwnd:
            flags = 0x0001 | 0x0002 | 0x0010          # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)   # HWND_TOPMOST: jump to the front
            user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags)   # HWND_NOTOPMOST: but do not stay pinned
    except (AttributeError, OSError):
        return


class Term:
    def __init__(self):
        self.fd = None
        self.old = None
        self.active = False

    def setup(self):
        if WIN:
            enable_windows_ansi()
        else:
            self.fd = sys.stdin.fileno()
            self.old = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        self.active = True
        out("\x1b[?1049h\x1b[?25l\x1b[2J")

    def restore(self):
        if self.old is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old)
            self.old = None
        if self.active:
            self.active = False
            try:
                out("\x1b[0m\x1b[?25h\x1b[?1049l")
            except OSError:
                pass  # the window is already gone; nothing left to restore


def read_keys_local():
    """Bytes typed in this window, without blocking."""
    if WIN:
        b = b""
        while msvcrt.kbhit():
            c = msvcrt.getch()
            if c in (b"\x00", b"\xe0"):
                b += {b"H": b"w", b"P": b"s", b"K": b"a", b"M": b"d"}.get(msvcrt.getch(), b"")
            else:
                b += c
        return b
    if select.select([sys.stdin], [], [], 0)[0]:
        return os.read(sys.stdin.fileno(), 64)
    return b""


def parse_keys(data):
    keys = []
    i = 0
    while i < len(data):
        c = data[i:i + 1]
        if c == b"\x1b" and data[i + 1:i + 2] in (b"[", b"O") and data[i + 2:i + 3] in ARROWS:
            keys.append(ARROWS[data[i + 2:i + 3]])
            i += 3
        else:
            keys.append(c.decode("latin-1").lower())
            i += 1
    return keys


# ---------------------------------------------------------------- game

class Game:
    def __init__(self):
        self.px, self.py = CW / 2, CH / 2
        self.hx = self.hy = 0
        self.hp = self.maxhp = 5
        self.inv = 0.0
        self.level = 1
        self.xp = 0
        self.kills = 0
        self.t = 0.0
        self.enemies = []   # [x, y, hp, kind]
        self.bullets = []   # [x, y, dx, dy, life]
        self.gems = []      # [x, y, value]
        self.fire_iv = 0.5
        self.fire_cd = 0.5
        self.dmg = 1
        self.speed = 10.0
        self.shots = 1
        self.spawn_cd = 1.0
        self.choices = None
        self.over = None    # "win" or "dead"
        self.open = {(0, 0)}
        self.note = ""

    def pchunk(self):
        return (min(GX - 1, int(self.px) // CW), min(GY - 1, int(self.py) // CH))

    def need(self):
        return 3 + self.level * 2

    def key(self, k):
        if self.over:
            return
        if self.choices:
            if k in ("1", "2", "3"):
                kind = self.choices[int(k) - 1][1]
                if kind == "rate":
                    self.fire_iv *= 0.8
                elif kind == "dmg":
                    self.dmg += 1
                elif kind == "spd":
                    self.speed *= 1.15
                else:
                    self.shots += 1
                self.choices = None
            return
        if k in HEAD:
            self.hx, self.hy = HEAD[k]
        elif k == " ":
            self.hx = self.hy = 0

    def spawn(self, stage):
        pc = self.pchunk()
        others = [c for c in self.open if c != pc]
        for _ in range(8):
            cx, cy = random.choice(others) if others and random.random() < 0.7 else pc
            if random.random() < 0.5:   # the chunk's outer left/right edge
                x = 0.5 if cx == 0 else W - 0.5
                y = cy * CH + random.uniform(0.5, CH - 0.5)
            else:                       # the chunk's outer top/bottom edge
                x = cx * CW + random.uniform(0.5, CW - 0.5)
                y = 0.5 if cy == 0 else H - 0.5
            if math.hypot(x - self.px, (y - self.py) * 2) > 14:
                kind = "Z" if random.random() < min(0.5, 0.05 + 0.1 * stage) else "z"
                self.enemies.append([x, y, 3 if kind == "Z" else 1, kind])
                return

    def update(self, dt):
        if self.over or self.choices:
            return
        self.t += dt
        if self.t >= GAME_LEN:
            self.over = "win"
            return
        # cells are about twice as tall as wide, so vertical motion is halved
        self.px = min(W - 0.01, max(0.0, self.px + self.hx * self.speed * dt))
        self.py = min(H - 0.01, max(0.0, self.py + self.hy * self.speed * dt * 0.5))
        self.inv = max(0.0, self.inv - dt)

        self.spawn_cd -= dt
        if self.spawn_cd <= 0:
            stage = int(self.t // 30)
            self.spawn_cd = max(0.25, 1.2 * 0.82 ** stage)
            self.spawn(stage)

        for e in self.enemies:
            vx, vy = self.px - e[0], (self.py - e[1]) * 2
            d = math.hypot(vx, vy) or 1.0
            sp = 3.0 if e[3] == "z" else 5.0
            e[0] += vx / d * sp * dt
            e[1] += vy / d * sp * dt * 0.5
            if d < 1.2 and self.inv <= 0:
                self.hp -= 1
                self.inv = 1.0
        if self.hp <= 0:
            self.over = "dead"
            return

        self.fire_cd -= dt
        if self.fire_cd <= 0 and self.enemies:
            self.fire_cd = self.fire_iv
            tgt = min(self.enemies, key=lambda e: math.hypot(e[0] - self.px, (e[1] - self.py) * 2))
            ang = math.atan2((tgt[1] - self.py) * 2, tgt[0] - self.px)
            for i in range(self.shots):
                a = ang + (i - (self.shots - 1) / 2) * 0.18
                self.bullets.append([self.px, self.py, math.cos(a), math.sin(a), 2.0])

        for _ in range(2):   # two substeps so a bullet cannot jump over an enemy
            for b in self.bullets:
                if b[4] <= 0:
                    continue
                b[0] += b[2] * BSPEED * dt / 2
                b[1] += b[3] * BSPEED * dt / 2 * 0.5
                b[4] -= dt / 2
                if not (0 <= b[0] < W and 0 <= b[1] < H):
                    b[4] = 0
                    continue
                for e in self.enemies:
                    if e[2] > 0 and math.hypot(e[0] - b[0], (e[1] - b[1]) * 2) < 1.2:
                        e[2] -= self.dmg
                        b[4] = 0
                        if e[2] <= 0:
                            self.kills += 1
                            self.gems.append([e[0], e[1], 1 if e[3] == "z" else 2])
                        break
        self.bullets = [b for b in self.bullets if b[4] > 0]
        self.enemies = [e for e in self.enemies if e[2] > 0]

        keep = []
        for g in self.gems:
            if math.hypot(g[0] - self.px, (g[1] - self.py) * 2) < 1.6:
                self.xp += g[2]
            else:
                keep.append(g)
        self.gems = keep
        if self.xp >= self.need():
            self.xp -= self.need()
            self.level += 1
            self.choices = random.sample(UPGRADES, 3)

    def clock(self, secs):
        secs = max(0, int(secs))
        return "%d:%02d" % (secs // 60, secs % 60)

    def render(self, c):
        cx, cy = c
        ox, oy = cx * CW, cy * CH
        grid = [[" "] * CW for _ in range(CH)]

        def put(x, y, s):
            ix, iy = int(math.floor(x)) - ox, int(math.floor(y)) - oy
            if 0 <= ix < CW and 0 <= iy < CH:
                grid[iy][ix] = s

        for g in self.gems:
            put(g[0], g[1], "\x1b[36m*\x1b[0m")
        for b in self.bullets:
            put(b[0], b[1], "\x1b[97m.\x1b[0m")
        for e in self.enemies:
            put(e[0], e[1], ("\x1b[32mz" if e[3] == "z" else "\x1b[1;35mZ") + "\x1b[0m")
        put(self.px, self.py, ("\x1b[1;31m@" if self.inv > 0 else "\x1b[1;33m@") + "\x1b[0m")

        lines = None
        if self.over:
            lines = ["YOU SURVIVED!" if self.over == "win" else "YOU DIED", "",
                     "time %s   level %d   kills %d" % (self.clock(self.t), self.level, self.kills),
                     "", "press any key to quit"]
        elif self.choices and c == self.pchunk():
            lines = ["LEVEL UP!  now level %d" % self.level, ""]
            lines += ["%d) %s" % (i + 1, u[0]) for i, u in enumerate(self.choices)]
            lines += ["", "press 1, 2 or 3"]
        if lines:
            top = (CH - len(lines)) // 2
            for i, text in enumerate(lines):
                grid[top + i] = list(text.center(CW)[:CW])

        # solid wall on the world's edge, a gap where a neighbouring chunk is
        wall = "\x1b[90m#\x1b[0m"
        left = wall if cx == 0 else " "
        right = wall if cx == GX - 1 else " "
        rows = ["\x1b[90m#" + ("#" * CW if cy == 0 else " " * CW) + "#\x1b[0m"]
        rows += [left + "".join(r) + right for r in grid]
        rows.append("\x1b[90m#" + ("#" * CW if cy == GY - 1 else " " * CW) + "#\x1b[0m")
        if self.note:
            status = self.note
        else:
            bar = min(10, int(10 * self.xp / self.need()))
            status = "HP %d/%d  Lv %d XP[%s] K %d  %s" % (
                self.hp, self.maxhp, self.level, "#" * bar + "-" * (10 - bar),
                self.kills, self.clock(GAME_LEN - self.t))
        rows.append(status[:WIN_COLS])
        return "".join("\x1b[%d;1H%s\x1b[K" % (i + 1, r) for i, r in enumerate(rows))


# ---------------------------------------------------------------- windows

MAC_SCRIPT = '''tell application "Terminal"
%s
set wid to id of front window
try
set w to window id wid
try
set number of columns of selected tab of w to %d
set number of rows of selected tab of w to %d
end try
delay 0.2
set b to bounds of w
set wd to (item 3 of b) - (item 1 of b)
set ht to (item 4 of b) - (item 2 of b)
set sw to 1440
set sh to 900
try
tell application "Finder" to set sb to bounds of window of desktop
set sw to item 3 of sb
set sh to item 4 of sb
end try
set position of w to {(sw - %d * wd) div 2 + %d * wd, (sh - %d * ht) div 2 + %d * ht}
end try
return wid
end tell'''


def mac_script(prefix, cx, cy):
    return MAC_SCRIPT % (prefix, WIN_COLS, WIN_ROWS, GX, cx, GY, cy)


def spawn_windows_os(argv, cx, cy, attempt, procs):
    """Windows: Windows Terminal placed and sized, then Windows Terminal plain, then a console window.

    The coordinator retries when no client connects, so each attempt is a
    simpler launch than the last. Whatever opens, the client then sizes itself
    and win_place() moves it onto its tile.
    """
    wt = None
    if attempt <= 1:
        x, y = 80 + cx * 430, 40 + cy * 520   # a first guess; win_place() corrects it
        wt = ["wt", "-w", "new", "--pos", "%d,%d" % (x, y), "--size", "%d,%d" % (WIN_COLS, WIN_ROWS)]
    elif attempt == 2:
        wt = ["wt", "-w", "new"]              # a Windows Terminal too old for --pos/--size
    if wt:
        try:
            procs.append(subprocess.Popen(wt + argv))
            return
        except OSError:
            pass   # Windows Terminal is not installed: use a console window instead
    procs.append(subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_CONSOLE))


def spawn_window(port, c, win_ids, procs, errors, attempt=1):
    cx, cy = c
    argv = [sys.executable, os.path.abspath(__file__), "--client", str(port), str(cx), str(cy)]
    if sys.platform == "darwin":
        cmd = "clear; exec " + " ".join(shlex.quote(a) for a in argv)
        cmd = cmd.replace("\\", "\\\\").replace('"', '\\"')
        script = mac_script('activate\ndo script "%s"\ndelay 0.3' % cmd, cx, cy)

        def work():
            try:
                r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=20)
                if r.returncode == 0 and r.stdout.strip().isdigit():
                    win_ids.append(int(r.stdout.strip()))
                else:
                    errors.append("osascript: " + (r.stderr.strip() or r.stdout.strip()))
            except (OSError, subprocess.SubprocessError) as ex:
                errors.append("osascript: %s" % ex)
        threading.Thread(target=work, daemon=True).start()
        return
    x, y = 200 + cx * WIN_COLS * 9, 100 + cy * WIN_ROWS * 19
    try:
        if WIN:
            spawn_windows_os(argv, cx, cy, attempt, procs)
        else:
            procs.append(subprocess.Popen(
                ["xterm", "-geometry", "%dx%d+%d+%d" % (WIN_COLS, WIN_ROWS, x, y), "-e"] + argv))
    except OSError as ex:
        errors.append("could not open a window: %s" % ex)


def close_windows(win_ids, procs):
    if sys.platform == "darwin" and win_ids:
        body = "\n".join("try\nclose (every window whose id is %d)\nend try" % i for i in win_ids)
        try:
            subprocess.run(["osascript", "-e", 'tell application "Terminal"\n%s\nend tell' % body],
                           capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError) as ex:
            print("could not close the client windows: %s" % ex)
    for p in procs:
        if p.poll() is None:
            p.terminate()


# ---------------------------------------------------------------- coordinator

def run_coordinator():
    if not WIN and not sys.stdin.isatty():
        sys.exit("survivor_term.py needs a real terminal (stdin is not a tty)")
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]
    clients = {}     # chunk -> socket
    spawned = {}     # chunk -> time of the last attempt
    tries = {}       # chunk -> attempts since the last connection
    win_ids, procs, errors = [], [], []
    connected = [0]
    game = Game()
    term = Term()

    if sys.platform == "darwin" and os.environ.get("TERM_PROGRAM") == "Apple_Terminal":
        try:
            subprocess.run(["osascript", "-e", mac_script("", 0, 0)], capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError) as ex:
            errors.append("could not place the first window: %s" % ex)

    def drop(sock):
        for c, s in list(clients.items()):
            if s is sock:
                del clients[c]
        try:
            sock.close()
        except OSError:
            pass

    def bye(*_):
        sys.exit(0)
    signal.signal(signal.SIGTERM, bye)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, bye)

    term.setup()
    try:
        out("\x1b[8;%d;%dt\x1b]0;%s\x07" % (WIN_ROWS, WIN_COLS, TITLE % (0, 0)))
        if WIN:
            threading.Thread(target=win_place, args=(0, 0), daemon=True).start()
        next_tick = time.time()
        over_at = None
        last_pc = (0, 0)
        while True:
            rl = [srv] + list(clients.values()) + ([] if WIN else [sys.stdin])
            r, _, _ = select.select(rl, [], [], max(0.0, next_tick - time.time()))
            data = b""
            for s in r:
                if s is srv:
                    conn, _ = srv.accept()
                    conn.settimeout(0.5)
                    try:
                        hello = conn.recv(2)
                    except OSError:
                        hello = b""
                    if len(hello) == 2 and hello[0] < GX and hello[1] < GY:
                        c = (hello[0], hello[1])
                        if c in clients:
                            drop(clients[c])
                        clients[c] = conn
                        tries[c] = 0
                        connected[0] += 1
                    else:
                        conn.close()
                elif s is sys.stdin:
                    d = os.read(sys.stdin.fileno(), 64)
                    if not d:
                        return
                    data += d
                else:
                    try:
                        d = s.recv(256)
                    except OSError:
                        d = b""
                    if d:
                        data += d
                    else:
                        drop(s)
            if WIN:
                data += read_keys_local()
            for k in parse_keys(data):
                if k == "\x03":
                    return
                if game.over and over_at is not None and time.time() > over_at + 1.0:
                    return
                game.key(k)

            now = time.time()
            if now < next_tick:
                continue
            next_tick = max(next_tick + 1.0 / TPS, now)

            pc = game.pchunk()
            if WIN and pc == (0, 0) and last_pc != (0, 0):
                win_raise(0, 0)
            last_pc = pc
            game.open = {(0, 0)} | set(clients)
            waiting = False
            if pc != (0, 0) and pc not in clients and not game.over:
                if now - spawned.get(pc, -99) > 6 and tries.get(pc, 0) < 3:
                    spawned[pc] = now
                    tries[pc] = tries.get(pc, 0) + 1
                    spawn_window(port, pc, win_ids, procs, errors, tries[pc])
                waiting = now - spawned.get(pc, -99) < 5
            game.note = "Opening window %d,%d ..." % pc if waiting else ""
            if not waiting:
                game.update(1.0 / TPS)
            if game.over and over_at is None:
                over_at = now

            out(game.render((0, 0)))
            for c, s in list(clients.items()):
                payload = game.render(c).encode()
                try:
                    s.sendall(struct.pack(">I", len(payload)) + payload)
                except OSError:
                    drop(s)
    except KeyboardInterrupt:
        pass
    finally:
        for s in list(clients.values()):
            try:
                s.sendall(struct.pack(">I", 0))
                s.close()
            except OSError:
                pass
        srv.close()
        term.restore()
        time.sleep(0.5)   # let the clients exit so their windows close without a prompt
        close_windows(win_ids, procs)
        print("Survivor.term: %s  level %d  kills %d  (%s)" % (
            game.clock(game.t), game.level, game.kills,
            {"win": "survived", "dead": "died"}.get(game.over, "quit")))
        print("windows opened: %d, clients connected: %d" % (len(win_ids) + len(procs), connected[0]))
        for e in errors:
            print("warning: " + e)


# ---------------------------------------------------------------- client

def run_client(port, cx, cy):
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.settimeout(None)
    sock.sendall(bytes([cx, cy]))
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    term = Term()
    term.setup()
    buf = b""
    had_player = True   # a new window opens in front already
    try:
        out("\x1b[8;%d;%dt\x1b]0;%s\x07" % (WIN_ROWS, WIN_COLS, TITLE % (cx, cy)))
        if WIN:
            threading.Thread(target=win_place, args=(cx, cy), daemon=True).start()
        while True:
            rl = [sock] + ([] if WIN else [sys.stdin])
            r, _, _ = select.select(rl, [], [], 0.05 if WIN else None)
            if sock in r:
                d = sock.recv(65536)
                if not d:
                    return
                buf += d
                frame = None
                while len(buf) >= 4:
                    n = struct.unpack(">I", buf[:4])[0]
                    if n == 0:
                        return
                    if len(buf) < 4 + n:
                        break
                    frame = buf[4:4 + n]
                    buf = buf[4 + n:]
                if frame is not None:
                    out(frame.decode())
                    if WIN:
                        has_player = b"@" in frame   # only the player is drawn as "@"
                        if has_player and not had_player:
                            win_raise(cx, cy)
                        had_player = has_player
            if WIN or sys.stdin in r:
                keys = read_keys_local()
                if keys:
                    sock.sendall(keys)
    except KeyboardInterrupt:
        # Ctrl+C in any window quits the whole game. Send it, then keep reading
        # until the coordinator hangs up: closing while frames are still unread
        # resets the connection, and the coordinator would never see the key.
        try:
            sock.sendall(b"\x03")
            sock.settimeout(2.0)
            while sock.recv(65536):
                pass
        except (OSError, KeyboardInterrupt):
            pass   # the coordinator is gone or Ctrl+C was pressed again: just close
    except OSError:
        pass   # the coordinator went away; just close this window
    finally:
        term.restore()
        sock.close()


def main():
    if len(sys.argv) >= 5 and sys.argv[1] == "--client":
        run_client(int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]))
    else:
        run_coordinator()


if __name__ == "__main__":
    main()
