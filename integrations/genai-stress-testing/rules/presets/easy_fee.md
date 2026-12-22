# Fictional demo rule: simple fee

For a non-negative integer amount in rupees, the fee is 100 rupees if the
amount is at least 10000 rupees. Otherwise, the fee is 0 rupees.

Implement `calculate_fee(amount)`, returning the fee as an integer in rupees.
Examples: 9999 returns 0, 10000 returns 100, and 10001 returns 100.
