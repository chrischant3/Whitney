def order_total(prices, discount=0):
    """The sum of the prices, less a discount given as a fraction."""
    return round(sum(prices) * (1 - discount), 2)
