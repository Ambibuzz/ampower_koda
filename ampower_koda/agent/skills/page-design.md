---
name: page-design
summary: designing the layout and look of a new Desk page, dashboard or custom screen, or a redesign the request asks for, before building it
stages: plan
---
Design the screen before planning its code. A screen looks good because of hierarchy, alignment,
spacing and restraint, not decoration. The target is a quiet, precise work tool that could have
shipped with Desk and is the best screen in it. A copy that keeps its reference's UI keeps the
reference's look: design only what is new or what the request asks to change.

**Start from the user and the data**
- Name the one question the user opens this screen to answer. Its answer is the focal point: the
  largest, first thing on the screen. Everything else supports it or waits behind a click.
- Look at real records with a read probe before choosing a layout: how many rows, the longest
  name, the largest number, which fields are often empty. Design for those, not for tidy
  sample data: say where long text is cut and how many rows show before paging or scrolling.

**Layout**
- Three levels at most: a summary (3 to 5 numbers, each a small muted label over a large value),
  the main view (table, chart, board or graph, given the full width), and detail on demand (a
  side panel, a drawer or an expanding row). Do not show everything at once.
- Group by spacing, not by boxes: tight inside a group (4 to 8px), wide between sections (24 to
  32px), one shared left edge. Do not wrap every region in a card; a card is for an item that
  is one of several alike.
- Desk is dense. Rows 32 to 36px, body text 13 to 14px, numbers right-aligned in tabular figures
  with the unit muted. Width goes to data, not padding.
- Say what happens at phone width: what stacks, what scrolls sideways, what is hidden.

**Type and colour**
- Hierarchy from size and weight on Desk's own scale (`--text-xs` 12px to `--text-3xl` 24px,
  `--weight-medium`, `--weight-semibold`). Two weights and three sizes are enough for a screen.
  Sentence case, the user's own words, no uppercase letter-spaced labels.
- The surface is neutral: Desk's greys for backgrounds, borders and text (`--bg-color`,
  `--fg-color`, `--border-color`, `--text-muted`, `--heading-color`). A region gets a border or
  a shadow, never both.
- Colour carries meaning only: status (Desk's green, orange, red, blue and grey indicator
  colours), a positive or negative change, the current selection. One accent, on the single
  primary action. A number is not coloured because it is important; it is larger.
- Charts: one colour for one series, muted axes, values labelled directly, no legend for a
  single series. Pick the form from the question: a trend is a line, a comparison is bars, a
  share of a whole is one stacked bar. No pie or donut with more than four parts, no 3D.

**What makes a screen look generated; leave all of it out**
- Gradients, glass or blur effects, glows, large soft shadows, neon or saturated fills.
- A different colour for every summary card, coloured card backgrounds, icons inside coloured
  circles, emoji as icons or in headings.
- Centred hero titles, taglines, greeting text, decorative illustrations, a subtitle that
  restates the title.
- Pill shapes on everything, corner radius beyond Desk's (`--border-radius-sm` to
  `--border-radius-lg`), animation other than a quick fade or expand under 150ms.

**States are part of the design**
- Loading: rows or blocks in the shape of the content (`--skeleton-bg`), not a lone spinner.
  Empty: one line saying why it is empty and what to do next. Error: what failed and a retry.

**What the plan must hold**
- One sentence of direction (for example "a dense ledger of movements with one headline
  balance"), the focal point, and what you deliberately left out.
- The regions in reading order: what each shows, with which real fields, and its size relative
  to the others. Each control and what it changes. The three states of each region. Phone width.
- The type and colour roles used: which size and weight each kind of text gets, and the only
  places colour appears.
- Put all of this in the task description: the implementer builds from it and never sees this
  guidance. Keep acceptance criteria to what the user would check: the reading order, the
  focal value for a real record, each state, and a usable phone layout.
- When the app has its own design system (a Tailwind config, a component library), use its
  tokens and components instead of Desk's and say so in the plan.
