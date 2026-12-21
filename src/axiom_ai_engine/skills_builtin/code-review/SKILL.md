---
name: code-review
description: Review code changes for bugs, missed cases and broken tests before calling work done.
---
1. Find what changed: read the changed files fully, not only the lines that changed.
2. Look for, in this order: wrong behaviour, missed edge cases (empty input, errors, large input), security problems (paths, commands, untrusted input), and anything that breaks existing callers.
3. Run the project's tests with run_command. Report the real result; never say tests pass without output that shows it.
4. Report findings most important first, each with file and line, what goes wrong, and a suggested fix. Say plainly if it looks right.
5. Delegate the review to a reviewer helper for bigger changes, passing this checklist in the task.
