# QuickBite Support Design System

A calm, high-legibility workspace for food delivery support and refund review. Built with plain HTML, CSS, and JavaScript—no frontend frameworks, no build step, and no external CDN requests.

## Principles

1. **Quiet workspace, not a marketing page.** Chat is the primary surface on desktop; orders sit in a calmer secondary sidebar on the right so customers can verify details while reading replies.
2. **Hierarchy through type, space, and contrast.** Restraint over heavy borders, shadows, or gradient decoration.
3. **Truthful state.** Progress reflects real server status messages rather than simulated typing or token animation. Outcomes reflect actual committed database results.
4. **Accessible by default.** Semantic HTML, visible keyboard focus, `16px` input text to prevent mobile zoom, `aria-live` status updates, and `prefers-reduced-motion` support.

## Color Tokens

| Token | Value | Usage |
| --- | --- | --- |
| `--color-canvas` | `#f5f5f4` | Page background and primary open workspace |
| `--color-ink` | `#000000` | Headings, high-emphasis labels, active nav |
| `--color-body` | `#090909` | Primary body text, chat replies, order copy |
| `--color-primary` | `#1c1c1c` | Primary buttons, user message bubble, brand mark |
| `--color-on-primary` | `#ffffff` | Text and icons on `--color-primary` |
| `--color-secondary` | `#efefed` | Sidebar surface, subtle chips, code blocks, secondary fills |
| `--color-card` | `#f3f6f2` | Elevated panels, order cards, refund and ticket cards |
| `--color-border` | `#dcdcdb` | Hairline dividers and quiet outlines |
| `--color-destructive` | `#dc2626` | Errors, reject action text/border, cancelled/rejected state |
| `--color-accent-blue` | `#0055ff` | Links, keyboard focus ring, in-transit/open dots (sparingly) |
| `--color-accent-orange` | `#ff6400` | Pending/preparing indicator dots (sparingly) |

No gradients are used anywhere in the interface. Accent blue and orange are never used as filled buttons.

## Typography

- **Typeface:** Self-hosted variable **Inter** (`web/fonts/inter-latin-wght-normal.woff2` and `web/fonts/inter-latin-wght-italic.woff2`, SIL Open Font License 1.1 in `web/fonts/OFL-Inter.txt`).
- **Source:** Official `@fontsource-variable/inter@6.0.2` Latin WOFF2 files (upstream `rsms/inter`).
- **Fallback stack:** `"Inter Variable", "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif`
- **Monospace:** `ui-monospace, "SF Mono", SFMono-Regular, Menlo, Monaco, Consolas, monospace` (code spans and fenced blocks only).
- **Scale & Roles:**
  - Page heading (`h1`): `2.25rem` (`36px`), weight `500`, line-height `1.1`, letter-spacing `-0.02em`, `text-wrap: balance`.
  - Section heading (`h2`): `1.25rem` (`20px`), weight `500`, line-height `1.25`, letter-spacing `-0.01em`.
  - Card title (`h3`): `1rem` (`16px`), weight `600`, line-height `1.3`.
  - UI copy & metadata: `0.875rem` (`14px`), weight `400`–`500`, line-height `1.5`.
  - Chat prose & policy excerpts: `1rem` (`16px`), weight `400`, line-height `1.55`, max measure `68ch`, `text-wrap: pretty`.
  - Composer input: `1rem` (`16px`) across viewports to avoid iOS Safari auto-zoom.
  - Numeric values (order IDs, totals, fees, refund amounts, timestamps): `font-variant-numeric: tabular-nums`.
- Weights below `400` are never used under `18px`. Font smoothing is set once on the root element.

## Spacing, Radius & Elevation

- **Spacing scale:** `4px`, `8px`, `12px`, `16px`, `32px`, `40px`.
- **Outer padding:** `32px` vertical / `40px` horizontal on wide desktop (`>= 960px`); `16px` on mobile.
- **Max workspace width:** `1280px`, centered.
- **Border radius:** `6px` (code, small tags), `10px` (inputs, compact rows), `16px` (cards, panels, message bubbles), `24px` (elevated containers), `32px` (pill buttons, badges, sample chips).
- **Elevation:** Flat hairline borders by default. Optional subtle shadow only on primary floating/card containers: `0 0 0 1px #0000000d, 0 8px 16px #00000014`.

## Layout

### Support Chat (`index.html`)
- **Desktop (`>= 960px`):** Quiet top header bar, then a 2-column grid: primary chat workspace (`minmax(0, 1fr)`) on the left and a sticky orders sidebar (`360px`) styled on `--color-secondary` on the right.
- **Mobile (`< 960px`):** Single column with zero horizontal overflow. Chat comes first with a sticky composer docked to the bottom of the viewport, followed by the stacked orders panel.

### Admin Review (`admin.html`)
- Same header bar and max-width container.
- Balanced 2-column grid for **Pending refunds** and **Open tickets**, collapsing to a single column on smaller viewports.
- Refund review cards use `--color-card`, `16px` radius, clear tabular rupee amounts, and pill actions (`Approve` primary `#1c1c1c`, `Reject` outlined destructive `#dc2626`).

## Safe Markdown Subset (`web/markdown.js`)

Assistant replies and policy source excerpts are rendered via a pure DOM builder (`createElement` / `createTextNode`). User messages and unknown roles stay literal plain text. Raw HTML is never parsed or injected.

Supported syntax:
- Headings (`#` through `######`, mapped to descending `h3`–`h6` inside message cards)
- Paragraphs (blank line separates paragraphs; single line breaks become `<br>`)
- Ordered lists (`1. item`, `2) item`, preserves starting number and nested lists)
- Unordered lists (`- item`, `* item`, `+ item`, supports nested lists)
- Fenced code blocks (```` ```lang ```` ... ```` ``` ````)
- Inline code (`` `code` ``)
- Strong (`**bold**`, `__bold__`), emphasis (`*italic*`, `_italic_`), and combined (`***bold italic***`)
- Links (`[label](url)`) restricted strictly to `http:` and `https:` URLs (`target="_blank"`, `rel="noopener noreferrer"`); unsafe schemes render literally as plain text
- Backslash escapes for Markdown punctuation (`\*`, `\_`, `` \` ``, `\[`, `\]`, `\\`)
