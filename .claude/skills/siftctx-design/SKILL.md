---
name: siftctx-design
description: Siftctx's design system — brand colours, logo use, type, spacing and component rules for every surface users see (dashboard.html, popover.html, the tray and menu bar, the VS Code extension's views, status bar and webview, docs images). Use before changing how any of them look, adding a card, chart, button or icon, or when asked to make the UI modern, compact or on-brand.
---

# Siftctx design system

One look across the dashboard, the menu-bar popover, the tray and the VS Code
extension. Calm, dense, numbers first. Native-feeling, no decoration that
doesn't carry information.

## Hard constraints

- No external fonts, scripts, CDNs or images. Everything is inline; the pages
  work offline and send nothing off the machine.
- Light and dark both work. Pages follow `prefers-color-scheme`; the dashboard
  also honours `data-theme`.
- Every number says what it counts. "X% less tool output" sits next to the
  share of all tokens; money says "est." (see CLAUDE.md, honest numbers).
- User-facing text is plain and short. No marketing words.

## Logo

Defined once in `siftctx/brand.py`; `scripts/make_brand.py` writes every logo
file and `tests/test_brand.py` checks they match. Never hand-draw or edit a
logo file — change `brand.py` and rerun the script.

| Form | Where | Source |
| --- | --- | --- |
| Tile (white mark on indigo gradient, mint dot) | dashboard header, popover header, app icon, VS Code extension icon and webview tab, Windows/Linux tray | `brand.tile_svg(id)`, `brand.tile_image(size)` |
| Glyph (mark in one colour) | macOS menu bar (template image), VS Code activity bar, status bar (`$(siftctx-logo)`), empty states | `brand.glyph_svg()`, `brand.glyph_image()`, `media/siftctx.woff` |

- The glyph is always one colour (`currentColor` or black for template use) so
  the OS or theme can tint it.
- Use the logo, not a generic codicon or emoji, wherever Siftctx itself is
  meant (status bar, panel tab, view headers, "not running" states).
- Min size: tile 16px, glyph 12px. Keep clear space of 1/4 the icon size.

## Colour tokens

Brand colours come from `brand.py`; UI tokens derive from them.

| Token | Light | Dark | Use |
| --- | --- | --- | --- |
| `--brand` | `#6366f1` | `#818cf8` | primary actions, active tab, chart series, links |
| `--brand-deep` | `#3730a3` | `#4f46e5` | gradients, pressed state |
| `--mint` | `#0d9488` | `#5eead4` | "saved" figures, live dot, positive change |
| `--warn` | `#b45309` | `#fbbf24` | near a limit |
| `--bad` | `#dc2626` | `#f87171` | limit reached, errors, not running |
| `--page` | `#f6f7fb` | `#0b0c12` | page background |
| `--surface` | `#ffffff` | `#13141c` | cards |
| `--ink` / `--ink-2` / `--ink-3` | `#12131a` / `#5b6070` / `#8b90a0` | `#eceef4` / `#a0a5b4` / `#6b7080` | text levels |
| `--border` | `rgba(18,19,26,.08)` | `rgba(255,255,255,.07)` | hairlines |

- Saved tokens are mint; spend and limits are warn/bad; everything else is
  neutral or brand. Never use red/green alone to carry meaning — add a word or
  icon.
- Text on `--brand` is white. Check contrast ≥ 4.5:1 for body text.

## Type

- System stack only: `ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif`;
  mono `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`.
- Numbers use `font-variant-numeric: tabular-nums`.
- Scale (px): 11 label · 12 meta · 13 body (popover) / 14 body (dashboard) ·
  15 card title · 20 stat · 28–32 hero. Weights 500 / 600 / 700 only.
- Hero numbers: tight tracking (`-0.03em`), unit in a smaller dimmed span.
- Labels are sentence case, not upper case (except help section kickers).

## Space, shape, depth

- 4px grid: 4, 8, 12, 16, 20, 24.
- Radius: 14px cards (dashboard 16), 10px controls, 999px pills, 6px chips.
- Cards: `--surface`, 1px `--border`, soft shadow in light, none in dark.
- One accent glow at most per page (the hero), as a faint radial wash of
  `--brand`/`--mint`. No other gradients behind text.

## Components

- **Hero stat**: label, big number + unit, one line of context, optional
  sparkline/bars. Only one per surface.
- **Stat chip**: label over value, in a row of 2–4. Values truncate with an
  ellipsis, never wrap.
- **List rows**: name left (ellipsis on overflow, full name in `title`), value
  right in tabular nums. Shorten MCP tool names to `server · tool`.
- **Alert**: tinted surface (warn/bad at ~12%) with a coloured icon, one bold
  line, one action. Not a thick side border.
- **Buttons**: primary is filled `--brand` with white text; secondary is
  `--surface` + border; icon buttons are square with the same height.
- **Charts**: bars use `--brand`, today's/now bar may use `--mint`; future
  slots are faint. Charts keep a text/table equivalent.
- **Status dot**: mint with a soft ring when running, `--bad` when not.

## Surfaces

- **macOS menu bar** (`tray_mac.py`): glyph + number only (e.g. `2.7M`),
  monospaced digits. Details live in the tooltip and popover.
- **Popover** (`popover.html`, 340px wide): header (tile, name, status pill),
  optional alert, hero card with hourly bars, a 3-up chip row, top 3 tools,
  footer with money line and buttons. Fit without scrolling.
- **Dashboard** (`dashboard.html`): sticky top bar with tile + tabs pill,
  cards on a 1180px column, readable at 900px.
- **VS Code**: status bar `$(siftctx-logo) 2.7M`; tree views use codicons for
  rows and the logo for Siftctx-level nodes; the dashboard webview tab uses the
  tile icon.

## Checking your work

1. `uv run pytest -q tests/test_brand.py` and the full suite; `cd editors/vscode && npm test`.
2. Preview on a spare port: `uv run siftctx proxy --port 8799`, then open
   `http://127.0.0.1:8799/siftctx` and `/siftctx/popover` in light and dark.
   Stop the preview afterwards; don't touch the user's proxy on 8787.
3. Check long tool names, an empty store, an active limit alert and "not running".
