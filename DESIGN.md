# Design direction

update-center is a single-page operations console for a home Linux fleet. The visual
direction came from the owner's explicit request: a VMware vCenter-style dark admin
console. This file records that direction and the reasons behind the major decisions
so later changes stay consistent (antislop R-31, R-37).

## Dial

ENERGY 1 / RHYTHM 1 / MOTION 1.

The product is a tool you open to answer one question (what needs updating, what failed)
and then close. Quiet, dense, predictable beats expressive.

## Direction

- Dark navy console shell: top bar, left navigation rail, dense data grid. Chosen because
  the owner asked for a vCenter-like look and because this dashboard is used at night
  and next to Proxmox UI regularly.
- This is a deliberate reference to vCenter (owner's request), so the clone rule (R-30)
  does not apply; the layout is still tuned to update-center's own data.

## Palette

- Surfaces: `#0f1720` page, `#152130` panel, `#1a2b3c` raised header, `#101b27` side rail,
  `#0b1520` top bar. Navy neutrals carry the hierarchy, one dark theme only.
- Accent: `#3da9ff` (vSphere blue) for primary actions, active navigation, focus ring.
- Status: `#5fd08a` ok, `#e8b84b` warning, `#f26d6d` failure, always paired with text.
- Limits: three neutral families plus one accent and the three semantic statuses (R-29).

## Typography

- `ui-sans-serif, system-ui, "Segoe UI", Roboto, sans-serif`: native console font, no
  webfont download on a LAN-only tool, best readability at 12 to 14 px densities.
- Monospace only for data that must align (VM IDs, IPs, logs, keys).
- Table headers are 11 px uppercase with 0.08em tracking: the standard data-grid label
  style, scoped to column headers only, not used for prose labels.

## Shape, elevation, motion

- Radii: 4 px controls, 6 px cards and table, 8 px modals. Radius marks hierarchy, nothing
  is pill-shaped except status pills (real status labels).
- Shadows only on modals, menus and toasts to lift them above the grid (elevation reason).
- Backdrop blur only on modal scrims.
- Motion: row highlight for the host currently being processed is a static tint; no
  looping animation. Hover transitions are 0.12s on background/border.

## Icons and marks

- Navigation uses simple inline glyphs (inventory, list, plus, gear, menu) because they are
  functional markers, not decoration.
- The `UC` brand mark is a text monogram, kept as a placeholder until the owner supplies
  a real logo (R-23).
- Emoji are not used in UI text; the schedule indicator is the word "scheduled".

## Components worth keeping consistent

- One focal point per screen: the "Run workflow" primary button and the host table.
- Left rail groups Inventory and Administration, active item gets a left accent bar
  (desktop) or bottom accent line (mobile strip).
- Settings, Workflows, Add host, Audit log and logs open as dialogs over the host grid,
  so the table stays as background context.
