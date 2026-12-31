# Fictional banking rule: transfer fee

This is a fictional arithmetic exercise, not bank policy or financial advice.
Amounts are integer paise; 100 paise equals one rupee.

## Function contract

Implement the pure Python function `transfer_fee(amount_paise, is_digital)`.
Return an integer fee in paise. The amount must be a non-negative integer, not
a boolean, and `is_digital` must be a boolean. Return -1 for invalid input.

## Rule

A zero amount has a fee of 0. For a positive amount, a digital transfer costs
0 when the amount is at most 500000 paise and 1500 paise when it is above
500000. A non-digital transfer costs 2500 paise regardless of its positive
amount. The fee is separate from the transferred amount.

## Examples

| amount_paise | is_digital | expected fee |
|---:|:---:|---:|
| 0 | true | 0 |
| 0 | false | 0 |
| 1 | true | 0 |
| 500000 | true | 0 |
| 500001 | true | 1500 |
| 1 | false | 2500 |
| 500000 | false | 2500 |
| 500001 | false | 2500 |
| -1 | true | -1 |
| 1 | 1 | -1 |
| true | true | -1 |
| 1 | "true" | -1 |
