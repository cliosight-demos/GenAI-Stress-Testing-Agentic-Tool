# Fictional banking rule: deposit payout

This is a fictional arithmetic exercise, not bank policy or financial advice.
Amounts are integer paise; 100 paise equals one rupee.

## Function contract

Implement the pure Python function `deposit_payout(principal_paise, months)`.
Return the principal plus interest as an integer number of paise. Both
arguments must be integers, not booleans. The principal must be non-negative
and months must be between 0 and 12, inclusive. Return -1 for invalid input.

## Rule

For fewer than 6 completed months, interest is 0. For 6 through 11 completed
months, interest is 2% of the principal. For exactly 12 completed months,
interest is 5% of the principal. Round interest down to a whole paise before
adding it to the principal. Rates are for the entire period, not annualized
or compounded.

## Examples

| principal_paise | months | expected payout |
|---:|---:|---:|
| 0 | 12 | 0 |
| 10000 | 0 | 10000 |
| 10000 | 5 | 10000 |
| 10000 | 6 | 10200 |
| 10000 | 11 | 10200 |
| 10000 | 12 | 10500 |
| 101 | 6 | 103 |
| 101 | 12 | 106 |
| -1 | 6 | -1 |
| 10000 | 13 | -1 |
| true | 6 | -1 |
| 0 | -1 | -1 |
