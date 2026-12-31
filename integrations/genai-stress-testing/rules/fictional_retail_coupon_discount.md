# Fictional retail rule: coupon discount

This is a fictional arithmetic exercise, not a real retailer's promotion.
Amounts are integer paise; 100 paise equals one rupee.

## Function contract

Implement the pure Python function `coupon_discount(subtotal_paise, member)`.
Return an integer discount in paise. The subtotal must be a non-negative
integer, not a boolean, and `member` must be a boolean. Return -1 for
invalid input.

## Rule

For a member, a subtotal of at least 100000 paise qualifies for a discount
of 10%, capped at 20000 paise. For a non-member, a subtotal of at least
200000 paise qualifies for a discount of 5%, capped at 10000 paise. Otherwise
the discount is 0. Round the percentage discount down to a whole paise
before applying the cap. Return the discount alone, not the final price.

## Examples

| subtotal_paise | member | expected discount |
|---:|:---:|---:|
| 0 | true | 0 |
| 99999 | true | 0 |
| 100000 | true | 10000 |
| 199999 | true | 19999 |
| 200000 | true | 20000 |
| 200001 | true | 20000 |
| 199999 | false | 0 |
| 200000 | false | 10000 |
| 500000 | false | 10000 |
| -1 | true | -1 |
| true | true | -1 |
| 100000 | 1 | -1 |
