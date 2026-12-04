# deluxeZ — Style & Design Rules

Single source of truth for look & feel: `theme.py` (colors, sizes, timings).
All painting lives in `ui.py` and uses QPainter only.

## Window

- Frameless tool window, always on top, translucent background.
- Collapsed capsule 260×48 (pill, radius 24); expanded panel 540×300 in two
  columns, radius 24. Expand/collapse grows the window sideways from its
  horizontal center, so the capsule never shifts on screen.
- High-DPI: antialiasing + text antialiasing + smooth pixmap transform on
  every paint; shell icons fetched at 256 px and downscaled, never upscaled.

## Color (dark, monochrome)

- Background gradient `#1a1a1c` → `#0d0d0f`; top edge 1 px `#ffffff` @15%;
  soft inner glow `#ffffff` @5% along the top.
- Text: primary `#f4f4f6`, secondary `#9c9ca3`.
- Bars: track `#2a2a2e`, fill gradient `#ffffff` → `#b8b8bd`.
- Dividers and row hover: `#ffffff` @6%.
- Semantic color only where it encodes state: disk green/yellow/red,
  mic LIVE dot `#ef4444`. No decorative accents in the chrome.

## Typography

- Families: Inter, Manrope, fallback Segoe UI (`theme.FONT_FAMILIES`).
- Tabular figures (`tnum`) everywhere numbers appear — values never jitter.
- Sizes (pt): label 11.5, value 13, title 12.5, small 10.5, body 11;
  per-role letter-spacing in `theme.py`.

## Icons

- QPainter only, no PNG assets. Mic glyph = rounded capsule + `drawArc`
  horseshoe + `drawLine` leg, 1.5 px round-cap pen; diagonal strike when muted.
- App and folder icons come from the Windows shell (`QFileIconProvider`),
  cached by path; `.lnk` resolved to target before fetching.

## Motion

- Expand/collapse: `FADE_MS`, OutCubic; width and height interpolate with
  progress around a fixed horizontal center (`Island._center_x`).
- Press effect: 55 ms down / 190 ms OutBack up, scale 0.93 + 1.5 px offset.
- Mic toggle knob: 180 ms OutBack; white knob right = mic live,
  `#3a3a3e` knob left = muted.
- Every animation ≤ 200 ms. Nothing modal, nothing blinking.

## Layout grid (expanded, px from panel top)

- Metrics 38 (+24/row) · apps 144 · quick access 224 (+24/row, 6 rows) ·
  disk bar 376 / disk text 386 · mic row 402 · divider 422 · menu 427 (+18/row).
- Side margins 18 px; hover/press highlights extend 6 px beyond the text.

## Rules for new rows and sections

- New row = shift everything below it and grow `theme.EXPANDED_HEIGHT`;
  keep 8 px breathing room before the disk block and 7 px bottom padding.
- Hit rects get ±4 px slack (see `_mic_toggle_at`); hover state is resolved in
  `_poll_pointer`; clicks resolve in `mouseReleaseEvent` with a <4 px move
  threshold (more = window drag).
- Settings that survive restarts go to `settings.py` / `settings.ini`.
