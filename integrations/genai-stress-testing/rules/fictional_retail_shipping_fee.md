# Fictional retail rule: shipping fee

This is a fictional arithmetic exercise, not a real retailer's policy.
Amounts are integer paise; 100 paise equals one rupee.

## Function contract

Implement the pure Python function `shipping_fee(subtotal_paise, priority)`.
Return an integer shipping fee in paise. The subtotal must be a non-negative
integer, not a boolean, and `priority` must be a boolean. Return -1 for
invalid input.

## Rule

An order with a zero subtotal has a fee of 0. For a positive subtotal below
50000 paise, the standard fee is 6000 paise; at 50000 paise or above it is
0. If priority is true for a positive subtotal, add 2500 paise to the
standard fee. The fee is separate from the subtotal.

## Examples

| subtotal_paise | priority | expected fee |
|---:|:---:|---:|
| 0 | false | 0 |
| 0 | true | 0 |
| 1 | false | 6000 |
| 1 | true | 8500 |
| 49999 | false | 6000 |
| 49999 | true | 8500 |
| 50000 | false | 0 |
| 50000 | true | 2500 |
| 50001 | true | 2500 |
| -1 | false | -1 |
| true | false | -1 |
| 1 | 1 | -1 |
