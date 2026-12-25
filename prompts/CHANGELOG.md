# Prompt changelog

**Frozen on 2026-12-25:** `single-v7` and `team-v4`. The held-out runs use these versions. Nothing is changed because of a held-out result.

## judge

- **v1** (2026-12-25) rates facts and policy separately using the human questions. Round one uses the cited clauses. Round two and agent runs also supply the reference decision and rules, as the raters saw them in round two.
- **v2** and **v3** (2026-12-25) were tried on round one only and dropped. v2 explains how to check facts one by one. v3 has v1's words and "medium" instead of "low" reasoning effort. Agreement with P5 (Cohen's kappa, facts / policy): v1 0.48 / 0.44, v2 0.33 / 0.44, v3 0.26 / 0.35. **v1 is final.** This was decided before round two was judged.

## single

- **v1** (2026-12-16): first version. One agent with every tool. The full policy, procedures and fraud playbook are added below the prompt because policy search does not exist yet.
- **v2** (2026-12-17): written after reading v1's failures on 26 training cases. Adds the `work_out` calculator (v1 worked out 1563.31 - 963.61 as 600.00 and treated tomorrow as past), a strict order of checks (v1 declined a 19,064 EGP case that must be escalated), and code that refuses a decision without its action (v1 decided "refund" and never filed it).
- **v3** (2026-12-17): v2 still proposed a refund over the escalation limit, so the code now refuses it. Spells out the order of the `CRN` rules and when DHP-7.4 applies, which v2 misread. Training sample: v1 15 of 26, v2 21 of 26.
- **v4** (2026-12-17): v3 fell to 18 of 26. It skipped lookups, and passed the amount limit by leaving the calculator empty. The code now demands the mandatory lookups and checks the payment itself. The prompt says what "one order on file" means and that a late case is declined.
- **v5** (2026-12-20): v4 took day 13 of a 14-day wait for day 14 and proposed the refund. The same kind of mistake, comparing a date with a limit, was behind about a third of its failures on training and dev. `work_out` now compares every date with the policy in code (`services/agent/deadlines.py`), and the code refuses a decision that the dates rule out. The prompt no longer explains deadlines.
- **v6** (2026-12-25): the policy is no longer in the prompt. The agent gets the clauses that searches found for the likely dispute type, can search for more, and may cite only those. It also gets two to four solved train cases of the same type, and `work_out` asks how sure it is. Refused work is followed by a written reflection (ADR 0012).
- **v7** (2026-12-25): defines the six dispute codes. v6 had to pick a code before its first search, but the definitions had left the prompt together with the policy. On dev it never picked `AMT`, `NRC` or `SUB`, so those cases got the clauses and solved cases of `CRN`: 37 of 67 solved, against 52 for v5.
  - Same prompt, clearer refusals (2026-12-25): on dev, v7 named its clauses in the rationale but left `cited_clauses` empty, was told only to "cite the clauses", and sent the same decision until its reflections ran out (3 cases). A fourth case dropped fields after "give the amount". Both messages now name the field to fill in.

## team-v4

- **auditor-v4** (2026-12-25): gets the clauses that searches found instead of whole policy sections, solved train cases of the same type, its own reflections and the customer's earlier outcomes (ADR 0012). The investigator also sees the earlier outcomes. Its prompt is unchanged.

## team-v3

- **investigator-v3** and **auditor-v3** (2026-12-20): version 2 solved 41 of 67 training cases. The investigator spent its lookups on one transaction at a time and wrote "None" where no document was missing. The auditor did not see the earlier charge next to a duplicate, changed amounts and dates that code had worked out, and escalated for limits that code had already checked.

## team-v2

- **investigator-v2** and **auditor-v2** (2026-12-20): version 1 solved 18 of 67 training cases. The auditor never gave an amount, because the answer format left the field optional, and the investigator wrote "None" as the problem with a good document. Every field is required now, the reasons come before the decision, only clauses that were shown can be cited, and document problems come from a fixed list.

## team-v1

- **investigator-v1**, **auditor-v1** and **executor-v1** (2026-12-20) split evidence collection, policy review and action proposals. The router controls handoffs and limits.
