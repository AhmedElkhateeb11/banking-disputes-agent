# Prompt changelog

## single

- **v1** (2026-12-16): first version. One agent with every tool. The full policy, procedures and fraud playbook are added below the prompt because policy search does not exist yet.
- **v2** (2026-12-17): written after reading v1's failures on 26 training cases. Adds the `work_out` calculator (v1 worked out 1563.31 - 963.61 as 600.00 and treated tomorrow as past), a strict order of checks (v1 declined a 19,064 EGP case that must be escalated), and code that refuses a decision without its action (v1 decided "refund" and never filed it).
- **v3** (2026-12-17): v2 still proposed a refund over the escalation limit, so the code now refuses it. Spells out the order of the `CRN` rules and when DHP-7.4 applies, which v2 misread. Training sample: v1 15 of 26, v2 21 of 26.
- **v4** (2026-12-17): v3 fell to 18 of 26. It skipped lookups, and passed the amount limit by leaving the calculator empty. The code now demands the mandatory lookups and checks the payment itself. The prompt says what "one order on file" means and that a late case is declined.
