# SignalDART deterministic metrics and claim vocabulary

All money, ratios, and boundaries use `Decimal`; thresholds are inclusive.

- F1: `F1_EVENT`, `F1_COUNT` — distinct original CB events in the complete 365-day filing window.
- F2: `F2_NUMERATOR`, `F2_DENOMINATOR`, `F2_RATIO` — financing amount divided by current assets.
- F3: `F3_CURRENT`, `F3_PRIOR`, `F3_RESULT` — both same-period cumulative operating cash flows are negative.
- F4: `F4_CURRENT_LIABILITIES`, `F4_CURRENT_EQUITY`, `F4_PRIOR_LIABILITIES`, `F4_PRIOR_EQUITY`, `F4_CURRENT_RATIO`, `F4_PRIOR_RATIO`, `F4_DELTA_PP`.
- F5: `F5_BEFORE:<field>`, `F5_AFTER:<field>`, `F5_DIFF` — an immediate-version field comparison; each diff calculation has the matching before/after source roots.

F5 materiality applies to total amount, payment-date movement, purpose reallocation, maturity/conversion/option terms, counterparty entity, material collateral terms, and withdrawal/cancellation. Counterparty metadata and collateral `change_reason` remain reported but cannot trigger F5 alone.
