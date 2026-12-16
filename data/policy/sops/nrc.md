# Procedure: Goods or services not received (`NRC`)

Document code: SOP-NRC. Version 1.0. This procedure applies the Dispute Handling Policy. If they differ, the policy wins.

**SOP-NRC-1.** Identify the order and the promised delivery date from the order confirmation. If it is missing, ask for it (DHP-5.2).

**SOP-NRC-2.** If the delivery date has not passed, stop with `not_yet_eligible` (DHP-5.1).

**SOP-NRC-3.** Check the window in DHP-2.5 and any advisory under DHP-2.8.

**SOP-NRC-4.** Check the merchant's dispute rate and the fraud signals. If the customer may not have made the purchase, reclassify as `FRD` (DHP-7.6).

**SOP-NRC-5.** Ask the merchant for proof of delivery and set the case to `await_merchant` (DHP-5.3). Consider provisional credit under section 9.

**SOP-NRC-6.** When the reply time ends, apply DHP-5.4 or DHP-5.5. For partial delivery use DHP-5.6.
