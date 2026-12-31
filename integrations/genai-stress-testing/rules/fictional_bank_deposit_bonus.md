# Fictional banking rule: recurring-deposit bonus

This is a fictional arithmetic exercise, not bank policy or financial advice.
Amounts are integer paise; 100 paise equals one rupee.

## Function contract

Implement the pure Python function `recurring_deposit_bonus(monthly_paise, months)`.
Return an integer bonus in paise. Both arguments must be integers, not
booleans. The monthly amount must be non-negative and months must be between
0 and 12, inclusive. Return -1 for invalid input.

## Rule

Only exactly 12 completed months qualify for a bonus. For those months,
calculate 2% of `monthly_paise * 12`, round down to a whole paise, and cap
the result at 50000 paise. For fewer than 12 months return 0. The return value
is the bonus alone, not the deposits plus bonus.

## Examples

| monthly_paise | months | expected bonus |
|---:|---:|---:|
| 0 | 12 | 0 |
| 10000 | 0 | 0 |
| 10000 | 11 | 0 |
| 10000 | 12 | 2400 |
| 1 | 12 | 0 |
| 500 | 12 | 120 |
| 208333 | 12 | 49999 |
| 208334 | 12 | 50000 |
| 250000 | 12 | 50000 |
| 10000 | 13 | -1 |
| true | 12 | -1 |
| 0 | -1 | -1 |
