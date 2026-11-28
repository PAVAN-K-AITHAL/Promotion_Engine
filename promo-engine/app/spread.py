"""Exact splitting of money across lines (integer minor units only)."""


def spread(amount: int, weights: list[int]) -> list[int]:
    """Split `amount` across `weights` with the largest-remainder method.

    - Each part starts as floor(amount * w / total).
    - The few units left over go to the parts with the biggest remainders.
    - Ties go to the LATER line (so 1000 over three equal lines is 333, 333, 334).

    The parts always add up exactly to `amount`.
    """
    if amount < 0:
        raise ValueError("amount must be >= 0")
    if not weights:
        if amount:
            raise ValueError("cannot spread a non-zero amount over no lines")
        return []
    total = sum(weights)
    if total == 0:
        parts = [0] * len(weights)
        parts[-1] = amount
        return parts

    parts = [amount * w // total for w in weights]
    remainders = [amount * w % total for w in weights]
    left_over = amount - sum(parts)
    order = sorted(range(len(weights)), key=lambda i: (-remainders[i], -i))
    for i in order[:left_over]:
        parts[i] += 1
    return parts
