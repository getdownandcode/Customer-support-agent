# QB-007: English and Hindi support

Status: Planned · Priority: P2 · Dependencies: QB-001

**Goal:** Customers can use the support experience in English or Hindi.

**Requirements**
- Add an explicit language selector and persist the account preference; default to
  English. Translate navigation, errors, statuses, confirmations and refund flows.
- Request replies in the selected language through the existing hosted model.
  Preserve original policy citations and tool schemas; do not translate identifiers
  or let localization change eligibility, amounts or required confirmation.
- Handle English/Hindi affirmative and negative confirmation safely, including
  ambiguous replies. Keep original conversation text unchanged when switching.
- Use validly licensed Hindi glyph coverage with the current lightweight frontend;
  do not add a local translation model or a second vector database.

**Implementation / PR split**
1. Add language preference migration/API, small UI/server translation catalogs and
   locale-aware confirmation/error text; retain English fallback for missing keys.
2. Localize model instructions and UI; add bilingual fake-provider eval cases and
   a short human-reviewed acceptance sample before enabling Hindi publicly.

**Acceptance criteria**
- Preference survives reload; navigation, pending proposals and errors use it.
  Devanagari, mixed-script names and mobile layouts remain readable.
- Equivalent English/Hindi scenarios yield identical service amounts/statuses,
  ownership checks and source references; neither can skip explicit confirmation.
- Unknown policies still offer a handoff; provider failure shows a localized safe
  error. Historic messages/citations stay intact and tools keep their schema names.
- Automated tests need no keys. Record any human/live-language checks separately;
  fake-model success alone does not establish translation quality.

**Likely scope:** preference schema/migration, config/schemas, agent text, web catalogs, tests/evals.
**Validation:** bilingual confirmation/rule/source regressions, preference tests and UI mocks.
