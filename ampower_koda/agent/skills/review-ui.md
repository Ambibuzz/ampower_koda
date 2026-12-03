---
name: review-ui
summary: reviewing what a user sees and does on a changed screen (layout, hierarchy, states, phone width and visual quality of a page, form script or report)
stages: review
---
Review the screen the way its user meets it: what do they see first, can they do the job, does
it look like it belongs in Desk. Two axes, reported apart: the approved design, and the craft.

**How to see it**
- check_page gives the text, its order, and each label's position and height (x, y, h). A
  `{"layout": true}` step lists them at any moment; a `{"viewport": [390, 844]}` step shows
  phone width and what is cut off. Height tells you which text is largest; y tells you what
  comes first; a row's items share a y.
- Colours, font sizes, weights, spacing, radius and shadows are in the CSS. Read it and count:
  how many sizes, how many weights, how many distinct spacing values, how many colours.

**Axis 1: the approved design. Was the planned screen built?**
- Walk the plan's regions in order. Each is present, in the plan's reading order, and shows the
  fields the plan named with a real record's values.
- The focal point: the answer to the user's question is the largest text on first load and is
  visible without scrolling, at desktop and at phone width.
- Each control changes what the plan says it changes, visibly, and nothing else jumps.
- Each region has its three states. Loading keeps the shape of the content. Empty says why it
  is empty and what to do next: drive a filter to no results and read it. Error names what
  failed and offers a retry: read the handler.
- Where the plan states type and colour roles, a region that breaks them (a second accent, a
  coloured card, a gradient) is not the approved design.

**Axis 2: the craft. Each is what to check, what is wrong, and the fix**
- Hierarchy. One thing leads. Wrong: everything one size and weight, or several large bold
  things competing, or more than three sizes and two weights. Fix: name the text that should
  lead and step the rest down.
- Grouping. Related things sit closer than unrelated ones. Wrong: equal gaps everywhere, a box
  around every region, a card inside a card. Fix: tighten inside groups, widen between
  sections, remove the boxes.
- Alignment. One left edge per column, numbers right-aligned in tabular figures, a row's items
  on one line. Wrong: ragged edges, centred text in a data view, numbers that do not line up.
- Density. Rows of 32 to 36px and body text of 13 to 14px. Wrong: five rows where fifteen fit,
  padding larger than the content it surrounds, a summary card as tall as the table.
- Colour. A neutral surface; colour only for status, a positive or negative change, selection,
  and one accent on the primary action. Wrong: a fixed hex or rgb value, a colour per card,
  colour used to make a number look important.
- Consistency. The same thing looks the same everywhere: one date format, one status style,
  Desk's own buttons, fields and indicators and no lookalikes of them.
- Words. Labels in the user's own terms, sentence case, values formatted with their unit.
  Wrong: "undefined", "null", "NaN" or "[object Object]" anywhere in the text, a raw record
  name with no link, a title restated as a subtitle, placeholder text.
- Phone width. Nothing cut off that cannot be scrolled to, no unreadably small labels, the
  order still makes sense when the columns stack.
- Stability. check_page reports layout shifts, content that flashed and went, and animation
  that never stops. Each is a finding.
- The generated look. Gradients, glows, blur, emoji, icons in coloured circles, centred hero
  titles, pills on everything, large soft shadows. Name each with its CSS line.

**Severity**
- P0: the screen does not render or errors on load.
- P1: the user cannot read or do something (overlap, content cut off, a blank state, a dead
  control, "undefined" on screen, the focal value missing), or the approved design was not
  built.
- P2: a craft finding the user would notice. Give the exact line and the fix so it can be
  applied without another look.
- P3: taste.

**Report**
- Begin each issue with "design:" or "craft:". For each: the screen and region, what you did or
  the CSS line you read, what you saw, what the plan or the standard says, and the fix in one
  line.
