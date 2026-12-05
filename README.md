# Survivor.term

A horde-survival game played across several terminal windows. The world is a
2x2 grid of chunks and each chunk lives in its own window: walk off the edge of
one window and the next one opens beside it, lined up like tiles of a map.
Enemies and bullets cross the window borders too.

One file, Python 3, standard library only. Nothing to install.

## Run it

macOS or Linux:

```sh
curl -fsSLO https://raw.githubusercontent.com/ssoparkar/survivor-term/main/survivor_term.py
python3 survivor_term.py
```

Windows (PowerShell or Command Prompt, ideally inside Windows Terminal):

```powershell
curl.exe -fsSLO https://raw.githubusercontent.com/ssoparkar/survivor-term/main/survivor_term.py
python survivor_term.py
```

Or clone the repository and run the file.

| System | Windows open in | Notes |
|---|---|---|
| macOS | Terminal.app | Start it from Terminal.app so the first window joins the grid |
| Windows 10/11 | Windows Terminal | Falls back to plain console windows if Windows Terminal is not installed |
| Linux | xterm | Written, not tested |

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
  the grid. On Windows it runs `wt -w new --pos --size`; each window then
  finds itself by its title, measures itself and moves onto its tile, so the
  layout does not depend on the font or display scaling. If no client connects
  it retries with a plainer launch, ending with an ordinary console window.
  Linux uses `xterm -geometry`.
- **Drawing.** ANSI escape codes with absolute cursor positioning, no screen
  clears, no curses. Keys are read raw with `termios`/`tty` (`msvcrt` on
  Windows). Terminal settings are restored on exit, Ctrl+C or a crash.
- If a client window is closed by hand the game keeps running, and the window
  reopens the next time the player walks into that chunk.

## How it was tested

- **macOS:** launched for real; windows open, connect and close.
- **Windows:** an automated run on every push (`tests/windows_smoke.py`, on
  GitHub's Windows Server 2025 machines, which have Windows Terminal). It
  starts the real game, walks the player through three chunks so that two
  Windows Terminal windows open, types real keystrokes into those windows
  (a letter, an arrow key and Ctrl+C), takes screenshots, and checks that
  every window closes. It has not been played by a person on Windows.
- **Linux:** not tested.

## Known limits

- On a screen too small for four windows side by side (common on Windows
  laptops with display scaling), the windows stay fully on screen and overlap;
  the one the player walks into comes to the front.
- On macOS, started from a terminal other than Terminal.app (iTerm, Ghostty,
  ...), the first window is not moved into the grid; the other three still
  open in Terminal.app.
- macOS asks once for permission to control Terminal.app the first time a
  window opens.
- The game pauses for a moment while a new window opens.
