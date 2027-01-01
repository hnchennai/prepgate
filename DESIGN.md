# PrepGate DESIGN.md

Status: approved by the maintainer on 27 Nov 2026. The preview page (`docs/design/preview.html`) got the maintainer's yes on 9 Dec 2026. Look and feel only. Architecture lives in `docs/specs/v0.1.md`.
Every UI Builder follows this file. The UX reviewer checks against it. Changes need the maintainer's approval.

## 1. Visual theme
- Feels like an audit report, not a startup dashboard. Calm, dense, exact.
- The viewer is a bank CDO, often on a projector or a shared screen. Light theme only in v0.1.
- Numbers and evidence lead. Decoration never competes with data.
- The screen and the PDF evidence pack share the same tokens, so the pack looks like a print of the app.

## 2. Colour palette and roles
| Token | Value | Role |
|---|---|---|
| `paper` | #FAFAF7 | Page background |
| `surface` | #FFFFFF | Cards, tables, dialogs |
| `ink` | #14213D | Headings, primary text |
| `ink-muted` | #5B6475 | Secondary text, captions |
| `rule` | #E3E5E8 | Table lines, and the edge of cards |
| `field-border` | #7F8896 | The edge of inputs, selects, textareas and outline buttons: controls that only their border marks |
| `accent` | #0F5C6E | Primary buttons, links, focus ring, the one brand colour |
| `accent-soft` | #E3F0F2 | Selected rows, active nav |
| `pass` | #1E7B4F | Check passed, gate met |
| `warn` | #9A5B08 | Needs attention |
| `fail` | #B3261E | Blocker, gate not met |
| `pii` | #6B3FA0 | PII tags and masked values only |

Rules:
- Status is never colour alone. Every pass, warn and fail carries an icon and a word.
- `pii` purple is reserved. If something is purple, it is personal data or a mask.
- No gradients. No more than one accent on a screen.

## 3. Typography
- UI: Inter. Data values, column names, tokens, hashes: IBM Plex Mono.
- Tabular numerals everywhere numbers line up (`font-variant-numeric: tabular-nums`).
- Scale: 12 caption, 14 body, 16 lead, 20 section, 28 page title. Line height 1.5 body, 1.2 titles.
- Sentence case for all headings and buttons. No all caps except short tags (PAN, IFSC).
- Indian number format for amounts (1,00,000). Dates as 27 Nov 2026. Times in IST.

## 4. Components (shadcn/ui base)
- **Buttons:** one primary per screen (`accent`). Secondary is outline. Destructive is outline in `fail`, never filled.
- **Tables:** the main component. Sticky header, 40 px rows, right-aligned numbers, mono for values, zebra off, row hover in `accent-soft`. Horizontal scroll inside the table, never the page.
- **Check row:** icon + check name + result count + "why it matters" on expand. Same shape on screen and in the PDF.
- **PII tag:** purple outline pill with the class name (PAN, Aadhaar, Mobile). Masked values render in mono with a purple left rule.
- **Readiness card:** one per use case. Verdict word first (Ready, Ready with fixes, Not ready), then gates, then the score, then "cannot tell from this file".
- **Stepper:** Upload, Profile, Mask, Score, Evidence. Shows where a run is and what is done.
- **Cards:** 1 px `rule` border, 8 px radius, no shadow. Never a card inside a card.
- **Dialogs:** only for confirm and destructive actions. Forms live on the page.
- **Empty states:** one line on what goes here and one button. No illustrations.

## 5. Layout and spacing
- Desktop first: 1280 px design width, content max 1200 px, left nav 240 px.
- Spacing scale: 4, 8, 12, 16, 24, 32, 48. Section gap 32. Card padding 24.
- One job per screen. The run page reads top to bottom in pipeline order.

## 6. Depth and elevation
- Flat. Borders separate, shadows do not.
- One shadow level, for dialogs and menus only.

## 7. Interaction states
- **Hover:** background shift only. **Focus:** 2 px `accent` ring with 2 px offset, always visible on keyboard focus.
- **Disabled:** 40% opacity plus a reason beside the control.
- **Loading:** every route has grey placeholders shaped like the page, inside the app shell. No spinners. No layout jump.
- **Working buttons:** disabled at once, own verb ("Profiling...", "Masking..."), keep their width, stay pending until the new data is on screen.
- **Long jobs:** the stepper shows the current engine step and rows processed. After 8 seconds: "Still working. Large files take a few minutes."
- **Error:** says what failed, what was not changed, and what to do next. Never shows a cell value from the file.
- **Empty:** see components.

## 8. Motion
- Intensity 2 of 10. 150 ms ease-out for hover and focus, 200 ms for expand and collapse.
- Animate opacity and transform only. Nothing bounces, nothing loops.
- The score never counts up. It appears.
- `prefers-reduced-motion`: all transitions off.

## 9. Responsive behaviour
- Built for laptop and projector. Works down to 1024 px without loss.
- Tablet and phone: readable, single column, tables scroll sideways. Upload and masking setup are desktop tasks and say so on small screens.

## 10. Accessibility
- WCAG 2.2 AA. Text contrast 4.5:1 or better. Every token text is drawn in meets it on `paper`, `surface` and `accent-soft`. `field-border` is 3:1 or better on `paper` and `surface`.
- Full keyboard path through upload, column mapping, masking choices and export.
- Tables use real `<table>` markup with header scopes. Icons that carry meaning have text.
- No `axe` serious or critical findings on any page.

## 11. Evidence pack (PDF)
- A4 portrait, 20 mm margins, same fonts and colours as the app.
- Cover: dataset name, run id, date in IST, file hash, engine version, config versions.
- Every page footer: run id, page x of y, "Pre-flight check. Not a certification."
- Tables break cleanly across pages with repeated headers.
- Prints well in black and white: status carried by icon and word.

## 12. Do and do not
- Do show the evidence behind every number in one click.
- Do say what PrepGate cannot tell from the file.
- Do use plain words: "12,418 rows have no PAN", not "PAN completeness 87.6%".
- Do not use the words "compliant", "certified" or "guaranteed" anywhere in the UI or the pack.
- Do not show raw PII on any screen, in any sample, tooltip, chart, error or log.
- Do not use charts where a table reads faster. No pie charts, no gauges, no confetti.
