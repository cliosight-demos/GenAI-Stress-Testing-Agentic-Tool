# Fictional banking rule: minimum-balance fee

This is a fictional arithmetic exercise, not bank policy or financial advice.
Amounts are integer paise; 100 paise equals one rupee.

## Function contract

Implement the pure Python function `minimum_balance_fee(balance_paise, active_days)`.
Return an integer fee in paise. Both arguments must be integers, not booleans.
The balance must be non-negative and active days must be between 0 and 31,
inclusive. Return -1 for any invalid input.

## Rule

Charge 2500 paise if the account was active for at least 20 days and the
balance is strictly below 100000 paise. Otherwise charge 0. Use the supplied
balance directly; do not infer daily balances or exemptions.

## Examples

| balance_paise | active_days | expected fee |
|---:|---:|---:|
| 0 | 0 | 0 |
| 0 | 19 | 0 |
| 0 | 20 | 2500 |
| 99999 | 20 | 2500 |
| 100000 | 20 | 0 |
| 100001 | 31 | 0 |
| 1 | 31 | 2500 |
| 99999 | 19 | 0 |
| -1 | 20 | -1 |
| 0 | 32 | -1 |
| true | 20 | -1 |
| 0 | -1 | -1 |
