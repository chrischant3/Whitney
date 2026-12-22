from shop.pricing import order_total


def test_total_without_a_discount():
    assert order_total([10, 5]) == 15
