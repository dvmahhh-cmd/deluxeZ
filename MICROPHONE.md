# Microphone Control (v1.1)

## Purpose

System-wide mic mute without alt-tabbing: one toggle in the panel, one global
hotkey, one glance-able glyph in the collapsed capsule.

## Features

- Global hotkey **Ctrl+Alt+M** (`RegisterHotKey`) — works while the panel is
  collapsed or hidden.
- Mic row above the settings menu: QPainter mic glyph, label
  «Микрофон · <process>» while a whitelisted app holds the mic, red LIVE dot,
  monochrome toggle.
- Collapsed capsule: 10 px mic glyph before the clock, crossed when muted;
  metric layout is not shifted by it.
- State sync: real system state wins at startup; persisted as
  `mic_muted=1/0` in `settings.ini`.

## Tech

- **pycaw + comtypes**: `AudioUtilities.GetMicrophone()` →
  `Activate(IAudioEndpointVolume)` → `GetMute` / `SetMute`.
  (`device.EndpointVolume` is None on current pycaw builds — the
  activate+cast path in `MicController` is the working one.)
- **ctypes** `RegisterHotKey` / `UnregisterHotKey` +
  `QAbstractNativeEventFilter` reading `WM_HOTKEY` on the Qt main thread;
  `MOD_NOREPEAT` prevents auto-repeat from flapping the toggle.
- **Registry poll (1 s)**:
  `HKCU\...\CapabilityAccessManager\ConsentStore\microphone\NonPackaged` —
  a subkey with `LastUsedTimeStop == 0` means that app holds the mic right
  now; names are paths with `#` instead of `\`. Whitelist: `theme.MIC_WHITELIST`
  (Discord, Telegram, MAX, Chrome, Edge, Roblox — OBS/recorders stay hidden).

## Files

- `microphone.py` — `MicController` (mute), `MicWatcher` (holder),
  `GlobalHotkey` (hotkey). All calls are fast, run on the main thread.
- `ui.py` — mic row, toggle, glyph, collapsed icon; `_set_muted()` is the
  single entry point for toggle, hotkey and persistence.
- `theme.py` — `MIC_*` constants; `settings.py` — `mic_muted` persistence.

## Design rules

- Mic icon: QPainter only (no PNG): rounded capsule + `drawArc` + `drawLine`
  leg, 1.5 px round-cap pen, antialiased; diagonal strike when muted.
- Toggle: pill 34×18, knob 14 px, 2 px inset; on = white knob right,
  off = `#3a3a3e` knob left; 180 ms OutBack.
- Red dot `#ef4444`, 6 px — only when the mic is NOT muted.
- Collapsed glyph sits inside the existing divider→clock gap.

## Status

Implemented in the local working copy; v1.1 release commit pending.
