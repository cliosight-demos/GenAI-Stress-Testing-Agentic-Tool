# Fictional Demo Rule: Quarterly Deposit Interest

This is a fictional arithmetic exercise, not bank policy or regulatory advice.

## Function contract

Implement `calculate_quarterly_interest(account, year, quarter)` in Python.
The return value is an integer number of paise, not rupees. One rupee is
100 paise. The `year` is an integer from 1 to 9998, and `quarter` is an
integer from 1 to 4. Quarter 1 is January to March, quarter 2 is April to June,
quarter 3 is July to September, and quarter 4 is October to December.
Use actual Gregorian calendar dates, including leap days.

`account` is a dictionary containing exactly:

- `opened`: the opening date as an ISO date string, `YYYY-MM-DD`;
- `closed`: the closing date in the same format, or `null` if not closed;
- `balances`: a dictionary mapping each relevant ISO date to that day's
  non-negative integer closing balance in rupees.

An account is active from its opening date through its closing date, both
inclusive. If it is not closed, it remains active. A closed date earlier than
the opening date is invalid. The balance for every active day within the
selected quarter is required; a missing or invalid required balance is an
error, not zero and not the previous day's balance. Only the exact date-string
keys for required active days are used. Ignore all other balance entries,
including malformed date keys and their values.

If the year, quarter, account shape, opening or closing date, required
balance, or closing-date order is invalid, raise `ValueError`. Booleans are
not valid integers here.

## Interest rules

Use the full daily closing balance to select the annual rate:

| Balance in rupees | Annual rate |
|---|---|
| At most 10,000 | 2.5% |
| Above 10,000 and at most 50,000 | 3.0% |
| Above 50,000 | 3.5% |

For each active day, calculate daily interest as
`balance_in_rupees * annual_rate / 100 / 365` rupees. Use a denominator of
365 even in leap years. Convert each day's interest to paise and round it down
to an integer before adding it. Sum those daily paise for the quarter; do not
round the sum again.

If the account closed strictly before the quarter's final date, no interest is
credited for that quarter: return 0 after validating the required balances.
Closing on the quarter's final date still qualifies for credit. If the account
has no active days in the quarter, return 0.

For an eligible account, return the sum if it is at least 100 paise (Rs 1);
otherwise return 0.

## Examples

- At Rs 10,000, daily interest is 68 paise; two active days total 136 paise.
- At Rs 10,001, daily interest is 82 paise; two active days total 164 paise.
- At Rs 50,000, daily interest is 410 paise; two active days total 820 paise.
- At Rs 50,001, daily interest is 479 paise; two active days total 958 paise.
- At Rs 5,000, daily interest is 34 paise; two active days total 68 paise,
  so the credited result is 0.
- Opening on March 31 includes that day. Closing on March 31 permits credit.
- Closing on March 30 yields 0 for the January-March quarter.
- A missing required daily balance raises `ValueError`.
