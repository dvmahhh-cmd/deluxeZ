# deluxeZ — Ideas & Backlog

Candidate features for future versions. Nothing here is committed to;
each item notes why it fits (or doesn't) the island UI.

## Near-term candidates (cheap, same stack)

- **Sound row** — system volume + speaker mute next to the mic row.
  pycaw render endpoint, same pattern as `microphone.py`; hotkey Ctrl+Alt+V.
- **Webcam indicator** — who is watching through the camera:
  ConsentStore `webcam` key, same polling as `MicWatcher`;
  dot/glyph in the collapsed capsule while the camera is held.

## Bigger items

- **Media widget** — current track + play/pause/next via WinRT
  `GlobalSystemMediaTransportControls` (Spotify, browsers, YouTube Music).
- **Top-3 processes** by CPU/RAM as compact rows under the metrics
  (psutil is already a dependency).
- **Timer / pomodoro** in the collapsed capsule: countdown replaces the clock.
- **CPU/GPU temperatures** — WMI / nvidia-smi; vendor-dependent and flaky,
  last priority.

## Shipped (for reference)

- **v1.0** — island UI: metrics (CPU/GPU/RAM/net), favorites row, quick access,
  disk C: bar, clock (manual override), settings menu, drag, tray-free design.
- **v1.1 (local, release pending)** — mic mute via pycaw, global Ctrl+Alt+M,
  mic row with monochrome toggle + LIVE dot, collapsed mini mic icon,
  Task Manager row in quick access. See `MICROPHONE.md`.
