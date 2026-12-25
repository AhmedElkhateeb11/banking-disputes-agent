# Worked examples

One file per dispute type, each with solved cases from the **train** split. The agent gets the file of the
likely type after its plan. `make leaks` fails if a held-out case ID or text appears here, and
`tests/test_learning.py` checks every example's case ID, decision, amount and clauses against the answer key.

The kinds of case were chosen by looking at what the agent got wrong on the dev split. The held-out split was
not used. Train, dev and held-out come from the same case generator, so a held-out case can be of the same
kind as an example, with other people, amounts, dates and wording.
