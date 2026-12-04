# deluxeZ — Style & Design Rules

Single source of truth for look & feel: `theme.py` (colors, sizes, timings).
All painting lives in `ui.py` and uses QPainter only.

## Window

- Frameless tool window, always on top, translucent background.
- Collapsed capsule 260×48 (pill, radius 24); expanded panel 540×312 in two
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
- Semantic color only where it encodes state: disk green/yellow/red.
  No decorative accents in the chrome.

## Typography

- Families: Inter, Manrope, fallback Segoe UI (`theme.FONT_FAMILIES`).
- Tabular figures (`tnum`) everywhere numbers appear — values never jitter.
- Sizes (pt): label 11.5, value 13, title 12.5, small 10.5, body 11;
  per-role letter-spacing in `theme.py`.

## Icons

- QPainter only, no PNG assets.
- App and folder icons come from the Windows shell (`QFileIconProvider`),
  cached by path; `.lnk` resolved to target before fetching.

## Motion

- Expand/collapse: `FADE_MS`, OutCubic; width and height interpolate with
  progress around a fixed horizontal center (`Island._center_x`).
- Expand is click-only: a left click on the collapsed capsule opens the panel
  (`mouseReleaseEvent`, move < 4 px). Hover never expands — a stray cursor
  pass must not pop the window over a game. Hover only highlights rows of an
  already-open panel and shows a pointing hand on the capsule.
- Collapse stays automatic: pointer away for `AUTO_COLLAPSE_DELAY_MS`.
- Press effect: 55 ms down / 190 ms OutBack up, scale 0.93 + 1.5 px offset.
- Every animation ≤ 200 ms. Nothing modal, nothing blinking.

## Layout grid (expanded, px from panel top)

- Two columns of 240 px each: side margins 18 px, `COLUMN_GAP` 24 px.
  Header (title, gear, clock) spans the full inner width.
- Left column: metrics 38 (+24/row) · divider 136 · apps 140 · tooltip 178 ·
  divider 199 · menu 203 (+16/row, 4 rows).
- Right column: «Быстрый доступ» caption 38 · rows 56 (+28/row, 6 rows) ·
  volume slider 228 (32 px row) · divider 264 · disk bar 272 / disk text 282.
- Volume slider is a child `QWidget` (`volume_slider.py`): track pill
  `#2A2A30` 6 px, gradient fill `#A78BFA` → `#EF4444` above 80%, knob
  `#E0E0E0` 12 px with shadow, «🔊 N%» label right. Drag/click/wheel ±5%.
  Persisted as `last_volume` in settings.ini.
- Hover/press highlights extend 6 px beyond the text of their column.

## Rules for new rows and sections

- New row = shift everything below it and grow `theme.EXPANDED_HEIGHT`;
  keep 8 px breathing room before the disk block and ~9 px bottom padding.
- Hit rects get ±4 px slack; hover state is resolved in
  `_poll_pointer`; clicks resolve in `mouseReleaseEvent` with a <4 px move
  threshold (more = window drag).
- Settings that survive restarts go to `settings.py` / `settings.ini`.
