# QuickBite interface

A quiet support workspace with self-hosted Inter. Rounded cards, pill controls and
measured spacing follow the supplied reference. A cool neutral palette and stronger
order hierarchy address the follow-up readability request. Branding and copy remain
QuickBite's; no proprietary font or reference-site assets are used.

| Role | Value |
|---|---|
| Canvas | `#f5f6f8` |
| Cards | `#ffffff` |
| Orders panel | `#edf2f8` |
| Primary ink / action | `#172033` |
| Body | `#334155` |
| Secondary text | `#5b6b80` |
| Borders | `#e0e6ee` |
| Status | Amber placed, blue preparing/on the way, green delivered, red refused |
| Spacing | 4, 8, 12, 16, 32, 40px |
| Radius | 6, 10, 16, 24, 32px; composer 24px |

Headings use a 30px display and 20px section title. Chat prose is 16px with a 1.55
line-height and a 68ch measure. Order IDs are 15px/600, totals 22px/600; dates and
fees are secondary. White cards separate orders from their softly tinted panel.
Chat owns the full workspace by default. A named Orders control reveals a
340px desktop sidebar, with a reversible 360ms opening / 230ms closing layout
transition. Desktop conversation and orders scroll independently. On mobile the
orders panel expands above chat; it is inert and hidden when closed. Escape or
Close returns focus to Orders; reduced-motion preferences disable movement.

The composer spans the chat panel with a compact 52px minimum height, and a
40px desktop or 44px mobile send target. Suggestions are compact pills; the
conversation retains the remaining vertical space. Enter sends,
Shift+Enter adds a line, and IME composition never submits. Reduced motion and
keyboard focus are supported. Variable normal/italic Inter WOFF2 files are local,
with the SIL OFL license in `fonts/OFL-Inter.txt`.

Assistant replies prioritize the direct answer using distinct, selectively bold key
facts, readable body copy and a restrained, secondary author label. Use semantic
paragraphs, lists, emphasis, headings and code.
Policy sources start collapsed in a keyboard-accessible disclosure to keep the answer visible.
Only HTTP/HTTPS Markdown links become links; HTML stays literal. User messages stay
plain text. Recursive formatting is capped with literal fallback. This is a safe
subset of Markdown, not a complete CommonMark implementation.

SSE streams actual progress and a final committed reply. Lost connections are
reconciled against the submitted message and known history; uncertain outcomes lock
sending until reload. A failed request is never automatically submitted again.
