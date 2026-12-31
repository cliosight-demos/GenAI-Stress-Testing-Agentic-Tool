# Fictional retail rule: loyalty points

This is a fictional arithmetic exercise, not a real loyalty-program policy.
Amounts are integer paise; 100 paise equals one rupee.

## Function contract

Implement the pure Python function `retail_earn_points(spend_paise, returned_paise)`.
Return an integer number of points. Both arguments must be non-negative
integers, not booleans, and the returned amount must not exceed the spend.
Return -1 for invalid input.

## Rule

Subtract the returned amount from the spend. Award 1 point per complete
10000 paise of net spend, rounding down. Do not award partial points, infer
membership status or perform any account action.

## Examples

| spend_paise | returned_paise | expected points |
|---:|---:|---:|
| 0 | 0 | 0 |
| 9999 | 0 | 0 |
| 10000 | 0 | 1 |
| 10001 | 0 | 1 |
| 20000 | 0 | 2 |
| 20000 | 1 | 1 |
| 20000 | 10000 | 1 |
| 20000 | 20000 | 0 |
| 10000 | 10001 | -1 |
| -1 | 0 | -1 |
| true | 0 | -1 |
| 10000 | -1 | -1 |
