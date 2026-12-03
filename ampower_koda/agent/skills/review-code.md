---
name: review-code
summary: reviewing changed Python or JavaScript (does it do what the plan asked, and is it written the way this app writes code)
stages: review
---
Review on two axes and report them apart. Code can follow every standard of the app and build
the wrong thing, or build exactly what the plan asked and break the app's conventions: one axis
must not hide the other. Finish the first axis before you start the second.

**Axis 1: the review contract**
The numbered criteria in REVIEW CONTRACT are the spec, and the implementation claims are what to
check, not proof. For each criterion, find the code in CURRENT CHANGE EVIDENCE that delivers it
and run it: call_method on two real records that differ (find them with a read probe), or
check_page for a screen. Each finding names its criterion and is one of:
- Missing or partial: the criterion is not delivered, or only part of it.
- Wrong: it looks done, but a real input gives the wrong result. Give the input, what came back
  and what the criterion says.
- Not asked for: a file no task names, or behaviour no criterion asks for. P2, unless it breaks
  something that worked before the request (then P1, a regression).
- For a copy, the reference is part of the spec: behaviour kept from it is correct even where a
  criterion is worded more strictly. A copied file written anew instead of edited usually drops
  behaviour: compare its server calls, parameters, response keys and states with the reference.
- Check a total against an independent read probe, not the code's own arithmetic. call_method
  runs as Administrator and undoes its writes, so judge permission checks from the source and a
  write from what the function returns.

**Axis 2: the app's standards**
- The target app sets the standard: peer files of the same kind in the app (another report,
  controller or page), its README or CONTRIBUTING, and lint settings at the app root
  (`pyproject.toml`, `.eslintrc`, `.pre-commit-config.yaml`). Where the app does a thing one way,
  that way overrides the list below. Name the peer file in the finding.
- Skip what STATIC CHECKS already reports.
- Koda's own conventions are standards too: client code that calls the server shows loading, an
  error with a retry, and an empty state, and drops a response that arrives after a newer one; a
  page's top-level names are its own, since page scripts share one scope; a copy keeps its
  reference's parameter names and response keys.
- Then this baseline, each a labelled judgement call ("possible feature envy") with its fix:
  - Mysterious name: it does not say what it does or holds. Rename it.
  - Duplicated code: the same logic in two hunks or files. Extract it once.
  - Long function: several jobs, or it needs section comments. Split it by job.
  - Feature envy: an endpoint or page doing a DocType's own work. Move it to that controller.
  - Repeated switches: the same if-cascade on a status in several places. One map.
  - Speculative generality: parameters, options or helpers the plan does not need. Delete them.
  - Middle man: a function that only forwards. Call the target (an endpoint that checks the
    caller is not one).
  - Swallowed failure: an `except` or default that hides an error from the user and the log.
  - Query in a loop: one query per row. Fetch once and look up.
  - Leftovers: debug output, commented-out code, unused imports, comments that narrate.

**Never a judgement call (P1)**
- A write whose filter a caller can make empty, code that removes records the request did not
  ask to remove, a document returned or changed with no permission check, a value formatted
  into SQL, a commit inside request code.

**Tests in .koda/tests**
- A test must be able to fail for the behaviour it names. Flag one whose expected value is
  computed the way the code computes it instead of a known value from a real record, and one
  that checks which calls were made instead of the result.

**Report in the verdict**
- Every issue has a severity; an issue without one blocks. Start its text with "plan:" or "app:".
- Plan findings carry their criterion; an unmet criterion needs a P0 or P1 issue. App findings
  carry no criterion and are P2 or P3, unless they cause a plan finding or fall under P1 above.
  Never mark a criterion unmet for an app finding.
- On a recheck after a repair, raise app findings only in the code the repair changed.
- For each issue: path:line, what you ran or read, observed against expected, and the fix in
  one line.
