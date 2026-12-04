"""S = 7115"""
from app.excursion import find_excursions


def series(vals, step=10):
    return [(i * step, v) for i, v in enumerate(vals)]


def test_no_excursion_in_range():
    assert find_excursions(series([5] * 100))[0] == []


def test_boundaries_2_and_8_are_in_range():
    assert find_excursions(series([8.0, 2.0] * 100))[0] == []


def test_long_high_run_is_one_excursion():
    ex, _ = find_excursions(series([5] * 10 + [8.5] * 100 + [5] * 10))
    assert len(ex) == 1 and ex[0].kind == "high" and ex[0].peak == 8.5


def test_short_blip_ignored():
    assert find_excursions(series([5] * 10 + [9] * 20 + [5] * 10))[0] == []


def test_gap_splits_the_run():
    pts = series([9] * 40) + [(1000 + i * 10, 9) for i in range(40)]         # 600 s hole in the middle
    ex, cov = find_excursions(pts, min_duration_s=600)
    assert cov["gaps_over_limit"] == 1 and ex == []                            # neither half reaches 600 s


def test_none_values_skipped():
    ex, cov = find_excursions(series([None, 5, None, 5]))
    assert ex == [] and cov["samples"] == 2


def test_low_excursion():
    ex, _ = find_excursions(series([1.0] * 100))
    assert ex[0].kind == "low" and ex[0].peak == 1.0
