---
name: code-style
summary: writing or editing any Python or JavaScript (applies to every code change; function and file size, structure, ordering, names, comments)
stages: implement
---
Write code a teammate can read once and maintain. The app's own style comes first: where a peer
file does something one way, do it that way, and leave code you were not asked to change as it
is.

- Small functions. A function does one job. Split it when it has several, or when it needs
  section comments to be readable.
- Small files. Keep a new file under about 300 lines. Split by responsibility, what changes
  together, not by layer.
- One owner for state. A page, a report or a feature is a class that owns its state and its
  methods, not loose functions sharing top-level variables. In Python, a document's logic lives
  on its DocType controller, and a whitelisted function is a thin entry that calls it.
- Top down. Public and higher-level functions come first; the small helpers they call sit below
  them.
- One statement per line, and names that say what a thing does or holds: no single letters, no
  abbreviations a newcomer must decode. A number with a meaning gets a named constant.
- Comments say why something is surprising, in short plain English. Never narrate what the next
  line does, and no banner comments.
- No abstraction until there are repeated concrete uses: no helper, option or base class for a
  need the plan does not have.
