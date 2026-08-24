# Stockflow Design System

> **Category:** Manufacturing ERP · daily ledger & voucher work  
> **Blend:** Clay (terracotta, molded depth, playful primary) + Intercom (warm cream canvas, border-first chrome, Fin Orange punctuation)  
> **Reference:** `stockflow-dashboard-preview.html`

A design system tuned for **8+ hours of table scanning, voucher entry, and accounting review**. Warm paper surfaces reduce glare; accent color is rationed so chrome stays quiet and data carries meaning.

---

## 1. Visual Intent

Stockflow sits between a factory floor tool and a finance desk. Users live in grids, toolbars, and voucher forms—not marketing pages. The palette therefore prioritizes:

- **Warm neutrals** over cold gray or pure white glare  
- **Neutral table chrome**—headers never use brand accent  
- **Semantic color only on data**—Dr/Cr amounts, status pills, alerts  
- **Two accent hues with distinct jobs**—terracotta for primary action, Fin Orange for punctuation  

Clay contributes **personality at the moment of action** (primary pill tilt, molded card shadow, 34px card radius). Intercom contributes **calm daily chrome** (cream canvas, oat borders, outlined secondary buttons, mono uppercase labels).

**One visual flourish:** terracotta primary button with tilt + hard-offset shadow on hover. Everything else stays restrained.

---

## 2. Accent Budget

Hard rule—violations cause eye fatigue at scale.

| Token | Hex | Allowed uses |
|---|---|---|
| `--accent` (Clay terracotta) | `#b46a46` | **One** solid primary CTA per viewport (e.g. + Dispatch slip). Focus ring fill derived from accent. |
| `--accent-fin` (Intercom Fin Orange) | `#ff5600` | Chart current-period bar, role badges, preview/banner labels, **link hover only** |
| `--fg` ink | `#111111` | Default links (underline), body text, secondary button labels |

**Never:**
- Terracotta or orange on table headers, row hovers, toolbar icon fills, or zebra stripes  
- Two solid accent-filled buttons for the same action in one viewport  
- Mint/teal row washes on ledger grids  

---

## 3. Color Palette

### Surfaces

| Token | Value | Role |
|---|---|---|
| `--bg` | `#faf6f0` | Page canvas — warm cream (Intercom) |
| `--surface` | `#ffffff` | Cards, panels, chrome lift, voucher body |
| `--surface-warm` | `#fff8f1` | Stat cards, toolbar band, menu hover (Clay oat) |
| `--surface-2` | `#ead6c7` | Chart inactive bars, decorative oat |
| `--fg` | `#111111` | Primary text (Intercom off-black) |
| `--fg-2` | `#2b211c` | Toolbar icon glyphs, emphasis |
| `--muted` | `#7b7b78` | Labels, hints, secondary text |
| `--meta` | `#9c9fa5` | Tertiary — menu hints, chart axis labels |
| `--border` | `#dedbd6` | Primary dividers (Intercom oat) |
| `--border-soft` | `#eaded4` | Inner dividers, menubar separator |

### Brand / Action

| Token | Value | Role |
|---|---|---|
| `--accent` | `#b46a46` | Primary buttons, active nav (scoped) |
| `--accent-on` | `#ffffff` | Text on terracotta fill |
| `--accent-hover` | `color-mix(in oklab, var(--accent), black 8%)` | Primary hover |
| `--accent-active` | `color-mix(in oklab, var(--accent), black 14%)` | Primary pressed |
| `--accent-fin` | `#ff5600` | Fin Orange punctuation |
| `--focus-ring` | `0 0 0 3px color-mix(in oklab, var(--accent), transparent 65%)` | Focus-visible ring |

### Accounting Semantics

**Always pair color with Dr/Cr label.** Color on amount cell only—not whole row.

| Token | Value | Role |
|---|---|---|
| `--dr` | `#9a4a08` | Debit text — owing, receivable |
| `--dr-bg` | `#fbf7f0` | Debit cell tint (barely there) |
| `--cr` | `#0a6b52` | Credit text — paid, settled |
| `--cr-bg` | `#f2faf6` | Credit cell tint |

### Status

Strong text, faint background. Apply to pill or single cell—not row-wide wash.

| Token | Value | Role |
|---|---|---|
| `--success` | `#4d8f5a` | Gate OK, fulfilled, success |
| `--success-bg` | `color-mix(in oklab, var(--success), transparent 88%)` | Success pill bg |
| `--warn` | `#c88735` | Pending, ungated, booking reserved |
| `--warn-bg` | `#fbf7f0` | Warning pill bg |
| `--danger` | `#c41c1c` | Error, overdue, negative stock, stale backup |
| `--danger-bg` | `color-mix(in oklab, var(--danger), transparent 90%)` | Danger pill / alert bg |

### Tables

Headers are **neutral warm charcoal**—never terracotta or orange.

| Token | Value | Role |
|---|---|---|
| `--table-head-bg` | `#5a4b43` | Sticky header (Clay charcoal) |
| `--table-head-text` | `#fff8f1` | Header label |
| `--table-zebra` | `#f3ebe3` | Even rows — neutral oat |
| `--table-hover` | `#ede4da` | Row hover — neutral only |
| `--table-total-bg` | `#eaded4` | Footer / total row |

---

## 4. Typography

**Display & body:** Inter (Saans stand-in). Weight 400 for headings—hierarchy from size and tracking, not boldness.

**Mono:** SF Mono — financial amounts, tabular nums, uppercase labels, menu hints, status pills.

| Role | Font | Size | Weight | Line height | Tracking | Notes |
|---|---|---|---|---|---|---|
| Page title | Mono | 12px (`--text-xs`) | 500 | 1.5 | 0.1em uppercase | Sticky section label |
| H1 | Inter | 32px (`--text-2xl`) | 400 | 1.0 | -0.03em | Dashboard title |
| H2 | Inter | 20px (`--text-lg`) | 400 | 1.0 | -0.03em | Section headings |
| Body | Inter | 16px (`--text-base`) | 400 | 1.5 | normal | Default UI text |
| Body small | Inter | 14px (`--text-sm`) | 400 | 1.5 | normal | Tables, cards |
| Stat value | Inter | 24px (`--text-xl`) | 400 | 1.0 | -0.03em | Card metrics, `tabular-nums` |
| Button | Inter | 16px | 400 | — | normal | Primary & secondary |
| Hint / pill | Mono | 12px | 500 | — | 0.04–0.1em | Uppercase labels |

### Principles

- **400-weight headings** — Intercom editorial calm; no 600/700 on display unless stat emphasis requires it  
- **Mono + uppercase** for wayfinding (menu hints, page label, role badge)—not for paragraphs  
- **`font-variant-numeric: tabular-nums`** on all currency, qty, and ledger columns  
- **Links:** ink + underline default; Fin Orange on hover only  

---

## 5. Spacing & Radius

Base unit: **4px**. Scale: 4, 8, 12, 16, 20, 24, 32, 48.

| Token | Value | Use |
|---|---|---|
| `--radius-sm` | 6px | Toolbar icons, secondary buttons, inputs |
| `--radius-md` | 14px | Tables, alerts, menu panels |
| `--radius-lg` | 34px | Stat cards, chart panels (Clay) |
| `--radius-pill` | 9999px | Primary CTA, status pills, badges |

**Clay vs Intercom radius split:** generous 34px on content cards; sharp 6px on utilitarian controls (Intercom).

---

## 6. Depth & Elevation

Border-first on chrome (Intercom). Molded shadow on content cards (Clay).

| Token | Definition | Use |
|---|---|---|
| `--elev-flat` | `none` | Menubar, flat bands |
| `--elev-ring` | `0 0 0 1px var(--border)` | Optional subtle edge |
| `--elev-clay` | inset + soft drop | Cards, tables, toolbar icons |
| `--elev-raised` | dual offset warm shadow | Card hover |
| `--elev-hard` | `-5px 5px 0 rgb(43,33,28)` | Primary button hover offset |

**No** heavy drop shadows on app chrome. **No** teal/mint gradients on toolbar icons.

---

## 7. Components

### Primary button (Clay)

```
Background: var(--accent)
Text: var(--accent-on)
Padding: 8px 18px
Radius: var(--radius-pill)
Hover: rotateZ(-3deg) translateY(-2px) + var(--elev-hard)
Active: flat, var(--accent-active), no transform
Focus: var(--focus-ring)
```

One per viewport. Copy example: **+ Dispatch slip**.

### Secondary button (Intercom)

```
Background: transparent
Border: 1px solid var(--fg)
Radius: var(--radius-sm)  ← sharp, not pill
Hover: var(--surface-warm) bg + scale(1.05)
Active: scale(0.95)
```

Use for all non-primary actions (+ Book order, + Bill, Logout).

### Stat card

```
Background: var(--surface-warm)
Border: 1px solid var(--border)
Radius: var(--radius-lg)
Shadow: var(--elev-clay)
Hover: var(--elev-raised)
```

Modifier classes: `.card.warn` (Dr-colored value), `.card.bad` (danger value).

### Data table (`.grid`)

```
Wrapper: var(--surface) bg, var(--radius-md), var(--elev-clay)
Header: var(--table-head-bg) / var(--table-head-text), sticky top
Zebra: var(--table-zebra)
Hover: var(--table-hover) — neutral oat, NOT accent tint
Numeric cols: .num → right-aligned, mono, tabular-nums
Links in cells: ink underline → Fin Orange hover
```

### Toolbar button (`.tbtn`)

```
Icon cap (.ico): 32×32, var(--surface) bg, var(--border), var(--elev-clay)
Hover: scale(1.05) on icon, var(--surface) row bg
Exit variant (.exit): danger-colored icon border
No gradient fills
```

### Status pill (`.pill`)

```
Padding: 2px 10px
Radius: pill
Font: mono 12px, 0.04em tracking
.pill-warn → warn-bg + dr text
.pill-ok → success-bg + cr text
```

### Alert card

```
Background: var(--danger-bg)
Border: dashed, left accent 3px solid var(--danger)
Radius: var(--radius-md)
```

### Chart panel

```
Border: 1px dashed var(--border)
Radius: var(--radius-lg)
Inactive bars: var(--surface-2)
Current period (last bar): var(--accent-fin)
```

### App chrome

Three sticky bands: **titlebar** (white) → **menubar** (cream bg) → **toolbar** (surface-warm). Border-bottom on each. Activity pane right rail: dashed left border (Clay).

---

## 8. Layout Patterns

### Dashboard shell

```
body.dashboard-page → flex column, 100vh, overflow hidden
.app-chrome → sticky top, flex-shrink 0
.dash-shell → flex 1, two-pane
  .dash-left → scrollable main (stats, tables, charts)
  .dash-right → 420px activity feed, dashed divider
```

Breakpoint **900px:** stack panes; activity pane max-height 45vh.

### Voucher / form pages (future)

Same chrome stack. Form body on `--surface` with `--border` field edges. Primary save = terracotta pill; cancel = secondary outlined.

---

## 9. Interaction States

| State | Rule |
|---|---|
| Hover (rows) | Background shift only—never change text to accent |
| Hover (links) | `--fg` → `--accent-fin` |
| Hover (primary btn) | Clay tilt + hard shadow—both fg and bg stay paired |
| Focus | `var(--focus-ring)` on all focusable elements; `:focus-visible` only |
| Disabled | Reduced opacity (~0.5); only state allowed to lower contrast |

Contrast targets: **4.5:1** normal text, **3:1** large text and icons. Hover/focus must not reduce contrast vs default.

---

## 10. Do's and Don'ts

### Do

- Use warm cream `--bg` for long sessions  
- Keep table headers on `--table-head-bg` charcoal  
- Pair Dr/Cr labels with colored amount cells  
- Scope terracotta to one primary CTA  
- Use Fin Orange sparingly—chart highlight, badges, link hover  
- Use molded `--elev-clay` on cards and tables  
- Use mono uppercase for menu hints and page labels  

### Don't

- Don't use `#CCFBF1` / mint row hovers—biggest fatigue source  
- Don't color table headers with brand accent  
- Don't fill toolbar icons with terracotta or orange gradients  
- Don't use bold (600+) on display headings by default  
- Don't apply status background to entire table rows  
- Don't show two terracotta primary buttons in one viewport  
- Don't use emoji as functional icons  

---

## 11. Token Contract (`tokens.css`)

Paste this block verbatim as the first `:root` in `base.html` or shared stylesheet.

```css
:root {
  /* Surfaces — Intercom warm + Clay oat */
  --bg: #faf6f0;
  --surface: #ffffff;
  --surface-warm: #fff8f1;
  --surface-2: #ead6c7;
  --fg: #111111;
  --fg-2: #2b211c;
  --muted: #7b7b78;
  --meta: #9c9fa5;
  --border: #dedbd6;
  --border-soft: #eaded4;

  /* Brand — Clay primary + Intercom Fin Orange */
  --accent: #b46a46;
  --accent-on: #ffffff;
  --accent-hover: color-mix(in oklab, var(--accent), black 8%);
  --accent-active: color-mix(in oklab, var(--accent), black 14%);
  --accent-fin: #ff5600;

  /* Accounting */
  --dr: #9a4a08;
  --dr-bg: #fbf7f0;
  --cr: #0a6b52;
  --cr-bg: #f2faf6;

  /* Status */
  --success: #4d8f5a;
  --success-bg: color-mix(in oklab, var(--success), transparent 88%);
  --warn: #c88735;
  --warn-bg: #fbf7f0;
  --danger: #c41c1c;
  --danger-bg: color-mix(in oklab, var(--danger), transparent 90%);
  --badge-bg: color-mix(in oklab, var(--accent-fin), var(--surface) 88%);
  --badge-text: var(--accent-fin);

  /* Typography */
  --font-display: "Inter", ui-sans-serif, system-ui, -apple-system, sans-serif;
  --font-body: "Inter", ui-sans-serif, system-ui, -apple-system, sans-serif;
  --font-mono: "SF Mono", ui-monospace, Menlo, monospace;
  --text-xs: 12px;
  --text-sm: 14px;
  --text-base: 16px;
  --text-lg: 20px;
  --text-xl: 24px;
  --text-2xl: 32px;
  --leading-body: 1.5;
  --leading-tight: 1.0;
  --tracking-display: -0.03em;

  /* Spacing */
  --space-1: 4px;
  --space-2: 8px;
  --space-3: 12px;
  --space-4: 16px;
  --space-5: 20px;
  --space-6: 24px;
  --space-8: 32px;

  /* Radius */
  --radius-sm: 6px;
  --radius-md: 14px;
  --radius-lg: 34px;
  --radius-pill: 9999px;

  /* Elevation */
  --elev-flat: none;
  --elev-ring: 0 0 0 1px var(--border);
  --elev-clay:
    rgba(0, 0, 0, 0.08) 0px 1px 1px,
    rgba(0, 0, 0, 0.03) 0px -1px 1px inset,
    rgba(0, 0, 0, 0.04) 0px -0.5px 1px;
  --elev-raised:
    8px 10px 24px rgba(128, 92, 70, 0.14),
    -8px -8px 20px rgba(255, 255, 255, 0.65);
  --elev-hard: rgb(43, 33, 28) -5px 5px 0;
  --focus-ring: 0 0 0 3px color-mix(in oklab, var(--accent), transparent 65%);

  /* Motion */
  --motion-fast: 150ms;
  --motion-base: 240ms;
  --ease-standard: cubic-bezier(0.2, 0, 0, 1);

  /* Tables */
  --table-head-bg: #5a4b43;
  --table-head-text: #fff8f1;
  --table-zebra: #f3ebe3;
  --table-hover: #ede4da;
  --table-total-bg: #eaded4;
}
```

---

## 12. Implementation Map

| Area | Target file |
|---|---|
| Global tokens + base styles | `core/templates/core/base.html` |
| Dashboard layout | `core/templates/core/dashboard.html` |
| Living reference | `stockflow-dashboard-preview.html` (Design Files) |

### Migration checklist

1. Replace `:root` tokens in `base.html` with §11 block  
2. Update `.btn-primary` → Clay pill + tilt hover  
3. Update `.btn-secondary` → Intercom outlined + scale hover  
4. Set `--table-head-bg` on `.grid th` — remove any teal/accent header  
5. Set `--table-hover` to neutral oat — remove mint (`#CCFBF1`)  
6. Links: ink default, Fin Orange hover  
7. Toolbar `.tbtn .ico`: flat surface + `--elev-clay`, no gradients  

---

## 13. Source Attribution

| Layer | Borrowed from |
|---|---|
| Warm cream canvas, oat borders, outlined secondary, mono labels, Fin Orange punctuation | Intercom |
| Terracotta primary, molded shadows, 34px cards, dashed panels, warm charcoal table headers, playful button tilt | Clay |
| Dr/Cr semantics, neutral table chrome, eye-soothing hover rules | Stockflow original palette (refined) |

**System name:** Stockflow Claycom (internal). Display name in UI: no change—product stays **Stockflow**.

---

*Last updated: Aug 2026 · Preview: `stockflow-dashboard-preview.html`*
