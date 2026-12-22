# Fictional demo rule: tiered fee

For a non-negative integer amount in rupees:

- If the amount is below 10000 rupees, the fee is 0 rupees.
- If the amount is at least 10000 and below 50000 rupees, the fee is 100 rupees.
- If the amount is at least 50000 rupees, the fee is 250 rupees.

Implement `calculate_fee(amount)`, returning the fee as an integer in rupees.
Examples: 9999 returns 0, 10000 returns 100, 49999 returns 100, and 50000
returns 250.
