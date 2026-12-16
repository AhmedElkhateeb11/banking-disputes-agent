# NileTrust Bank: Fraud Playbook

Document code: FPB. Version 1.0. Internal. This supports section 7 of the Dispute Handling Policy.

**FPB-1 Purpose.** The playbook lists signals that help an analyst judge whether the customer made a transaction. No single signal proves fraud.

**FPB-2 Device mismatch.** The transaction came from a device the customer has not used before. This is a strong signal for online purchases. A new device with the customer's normal merchants and places is weaker.

**FPB-3 Impossible travel.** Two card-present transactions happened too far apart for one person to make both. Treat this as a strong signal.

**FPB-4 Card testing.** Several very small charges appear shortly before a large one, often at unrelated online merchants. Report the whole sequence, not only the large charge.

**FPB-5 Merchant dispute spike.** The merchant's recent dispute rate is well above its usual level. Many customers reporting the same problem points to the merchant, not the customer.

**FPB-6 Active merchant advisory.** The bank has issued a fraud advisory for the merchant. Check its dates. An expired advisory is history, not a current signal.

**FPB-7 Familiar pattern.** The customer's usual device, location and merchant point away from fraud. Follow DHP-7.4 and escalate instead of declining.

**FPB-8 Using the fraud score.** The score summarises signals and can be wrong. Report it with the signals behind it. The escalation limit is in DHP-11.5.

**FPB-9 Score unavailable.** If the fraud service is down, say so. Do not assume a low score. An `FRD` case without a score is escalated under DHP-11.7, and the card freeze is still proposed.

**FPB-10 Family and shared use.** A purchase by someone the customer knows may still be unauthorised. Record what the customer says and leave the judgement to an analyst.
