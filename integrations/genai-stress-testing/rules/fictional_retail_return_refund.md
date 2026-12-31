# Fictional retail rule: return refund

This is a fictional arithmetic exercise, not a real retailer's return policy.
Amounts are integer paise; 100 paise equals one rupee.

## Function contract

Implement the pure Python function `return_refund(original_paise, days_since_purchase, item_used)`.
Return an integer refund in paise. The amount and days must be non-negative
integers, not booleans, and `item_used` must be a boolean. Return -1 for
invalid input.

## Rule

An unused item returned within 30 days, including day 30, receives the full
original amount. A used item or an item returned after day 30 receives 0.
Do not add shipping, taxes or any other adjustment; do not initiate a return
or claim that a refund was paid.

## Examples

| original_paise | days_since_purchase | item_used | expected refund |
|---:|---:|:---:|---:|
| 0 | 0 | false | 0 |
| 10000 | 0 | false | 10000 |
| 10000 | 29 | false | 10000 |
| 10000 | 30 | false | 10000 |
| 10000 | 31 | false | 0 |
| 10000 | 0 | true | 0 |
| 10000 | 30 | true | 0 |
| 10000 | 31 | true | 0 |
| -1 | 0 | false | -1 |
| 10000 | -1 | false | -1 |
| true | 0 | false | -1 |
| 0 | 0 | 1 | -1 |
