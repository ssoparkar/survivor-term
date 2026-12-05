# Survivor.term

A horde-survival game played across several terminal windows. The world is a
2x2 grid of chunks and each chunk lives in its own window: walk off the edge of
one window and the next one opens beside it, lined up like tiles of a map.
Enemies and bullets cross the window borders too.

One file, Python 3, standard library only. Nothing to install.

## Run it

```sh
curl -fsSLO https://raw.githubusercontent.com/ssoparkar/survivor-term/main/survivor_term.py
python3 survivor_term.py
```

Or clone the repository and run `python3 survivor_term.py`.

Best on macOS, started from Terminal.app, so the first window can be sized and
placed with the others. Use a terminal font where a window of 42x23 cells fits
four to a screen.

## Controls

| Key | Does |
|---|---|
| W A S D or arrow keys | Set a heading; you keep moving that way |
| Space | Stop |
| 1, 2, 3 | Pick an upgrade when you level up |
| Ctrl+C | Quit and close every window |

Firing is automatic at the nearest enemy. Walk over `*` gems for XP. Keys work
from whichever window has focus. Survive three minutes to win.

| On screen | Is |
|---|---|
| `@` | You (red while briefly invulnerable after a hit) |
| `z` | Slow enemy, 1 hp |
| `Z` | Fast enemy, 3 hp |
| `.` | Bullet |
| `*` | XP gem |
| `#` | Solid wall; a gap in the border leads to the next window |

Upgrades: fire rate, bullet damage, move speed, extra projectile.

## How it works

- **Coordinator.** The first window owns all game state and runs the loop at
  15 ticks per second. It listens on a localhost TCP port.
- **Clients.** Every other window is the same file started with
  `--client <port> <cx> <cy>`. It connects, draws the frame it is sent each
  tick, and forwards raw keypresses back. It holds no game state.
- **Windows.** On macOS the coordinator opens each client with `osascript`
  driving Terminal.app, sets it to 42x23 cells, measures it, and places it in
  the grid. Linux uses `xterm -geometry`; Windows uses `wt --pos --size`.
- **Drawing.** ANSI escape codes with absolute cursor positioning, no screen
  clears, no curses. Keys are read raw with `termios`/`tty` (`msvcrt` on
  Windows). Terminal settings are restored on exit, Ctrl+C or a crash.
- If a client window is closed by hand the game keeps running, and the window
  reopens the next time the player walks into that chunk.

## Known limits

- Tested on macOS only. The Linux and Windows paths are written but have not
  been run.
- Started from a terminal other than Terminal.app (iTerm, Ghostty, ...), the
  first window is not moved into the grid; the other three still open in
  Terminal.app.
- macOS asks once for permission to control Terminal.app the first time a
  window opens.
- The game pauses for a moment while a new window opens.
