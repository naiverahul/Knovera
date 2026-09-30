# Filter pane

Left-edge filter for any page that asks the user to narrow a list or a report.

Unified Ledger is the reference: `core/templates/core/report_unified_ledger.html`.

Styles: `core/static/core/filter-pane.css`. Behaviour: `core/static/core/filter-pane.js`. Both load from `core/templates/core/base.html`, so a page only adds markup.

## What it looks like

Closed, a 36px rail sits on the left of the page body:

```
┌──┐
│ ▽│   filter icon
│ >│   chevron. Means the pane opens to the right
└──┘
```

Open, the rail stays and a 268px pane slides out beside it. The chevron flips to `<`.

```
┌──┬──────────────────┐
│ ▽│ FILTERS          │
│ <│ From             │
│  │ To               │
│  │ Account          │
│  │ …                │
│  │ [Show]  [All]    │
└──┴──────────────────┘
```

On a phone (under 760px) the pane overlays the page instead of squeezing the grid. Print hides the rail and the pane.

## What goes in the pane

Anything that changes which rows the page shows:

- dates (From / To)
- account, party, product, item
- view, status, type
- the submit that applies them (`Show`)
- the link that clears them (`All` or `Clear`)

Leave these on the page, not in the pane:

- Print, Previous, Next, Export
- row actions, New, Save, Delete
- the instant grid search box (`.filterbox`, the `/` key). That filters the rows already on screen. It is not this pane.

One pane per page. Do not put a second filter bar above the table.

## Markup

Copy this. Keep the class names. Put the page's own fields inside the form.

```html
<div class="sf-shell">
  <div class="sf-filter no-print" data-sf-filter data-open="0"
       data-sf-remember="sf-filter-PAGE">
    <button class="sf-filter__tab" type="button"
            aria-expanded="false" aria-controls="sfFilterPane"
            aria-label="Show filters">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none"
           stroke="currentColor" stroke-width="1.8" stroke-linecap="round"
           stroke-linejoin="round" aria-hidden="true">
        <path d="M4 5h16l-6 7v6l-4 2v-8z"/>
      </svg>
      <span class="sf-filter__chev" aria-hidden="true">&gt;</span>
    </button>
    <aside class="sf-filter__pane" id="sfFilterPane" aria-label="Filters"
           aria-hidden="true" inert>
      <form class="sf-filter__form" method="get">
        <p class="sf-filter__title">Filters</p>
        <!-- page fields: label + input, stacked -->
        <div class="sf-filter__actions">
          <button class="btn small" type="submit">Show</button>
        </div>
      </form>
    </aside>
  </div>

  <div class="sf-work">
    <!-- title, summary, table, Print / Previous / Next -->
  </div>
</div>
```

Rules:

- `data-sf-filter` is required. The script ignores a pane without it.
- `data-open="0"` closed, `data-open="1"` open. Open on first paint when the page cannot show rows until a filter is chosen (no account yet).
- `data-sf-remember` is a sessionStorage key, unique per page (`sf-filter-unified-ledger`). Omit it if the pane should not remember.
- The chevron is the character `>` when closed and `<` when open. Do not replace it with a word or a different icon.
- The pane starts `inert` and `aria-hidden="true"` when closed, so hidden fields stay out of tab order. The script flips both.
- Keep real `<input>` / `<select>` names. Account and product pickers stay the search pane from [SEARCH_MENU.md](SEARCH_MENU.md). The select still lives in this form.
- Escape closes the pane. If a dialog is open (`role="dialog"` and `data-open="1"`), Escape closes the dialog first.

## Page layout

The shell is a row: rail, then the work column.

```css
.sf-shell{display:flex;align-items:stretch;min-height:0}
.sf-work{flex:1;min-width:0;min-height:0}
```

A full-height grid (Unified Ledger) makes `.sf-shell` `flex:1` inside a column that already fills the viewport, and gives `.sf-work` the scroll. A normal report can leave the shell at content height; the rail stretches with it.

Do not bring back `<form class="filters">` for these fields.
