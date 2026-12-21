from datetime import date

from app import config, planner
from app.planner import anticipation, suggest

TODAY = date(2026, 12, 5)


def setup_function(_):
    if config.config_path().exists():            # every test starts from the default settings
        config.config_path().unlink()


def movie(movie_id, popularity, opens, pull=None, copies=5, rotation=True):
    """A movie with one poster variant whose id is movie_id * 10."""
    return {"id": movie_id, "popularity": popularity, "release_date": opens, "pull_date": pull,
            "variants": [{"id": movie_id * 10, "copies": copies, "in_rotation": rotation}]}


def case(case_id, area, position, weight=3.0):
    return {"id": case_id, "area": area, "position": position, "weight": weight}


def test_opening_soon_counts_for_more_than_opening_later():
    assert anticipation(100, "2026-12-12", TODAY) > anticipation(100, "2027-03-01", TODAY)
    assert anticipation(100, "2027-01-04", TODAY) == 50     # 30 days out = half


def test_the_fade_speed_is_a_setting():
    config.save(anticipation_decay_days=60)
    assert anticipation(100, "2027-02-03", TODAY) == 50     # 60 days out = half


def test_most_anticipated_title_goes_in_highest_rated_case():
    cases = [case(1, "inside", 1, 1.0), case(2, "inside", 2, 4.0), case(3, "inside", 3, 3.0)]
    movies = [movie(1, 100, "2026-12-15"), movie(2, 50, "2026-12-15"), movie(3, 10, "2026-12-15")]
    assert suggest(cases, movies, TODAY) == {2: 10, 3: 20, 1: 30}


def test_opening_soon_can_beat_raw_popularity():
    far_but_buzzy = movie(1, 100, "2027-04-05")              # 121 days out: 100 / 5.03 = about 20
    near_and_rising = movie(2, 40, "2026-12-10")             # 5 days out: 40 / 1.17 = about 34
    cases = [case(1, "inside", 1, 4.0), case(2, "inside", 2, 1.0)]
    assert suggest(cases, [far_but_buzzy, near_and_rising], TODAY) == {1: 20, 2: 10}


def test_equal_ratings_fall_back_to_case_order():
    cases = [case(1, "inside", 1), case(2, "inside", 2)]
    movies = [movie(1, 90, "2026-12-15"), movie(2, 40, "2026-12-15")]
    assert suggest(cases, movies, TODAY) == {1: 10, 2: 20}


def test_outdoor_cases_get_what_is_playing_most_popular_first():
    cases = [case(1, "outdoor", 1), case(2, "outdoor", 2)]
    movies = [movie(1, 80, "2026-11-20"), movie(2, 90, "2026-11-20"), movie(3, 500, "2026-12-15")]
    assert suggest(cases, movies, TODAY) == {1: 20, 2: 10}   # the coming-soon movie stays inside


def test_movies_to_pull_are_never_suggested():
    cases = [case(1, "outdoor", 1), case(2, "inside", 1)]
    assert suggest(cases, [movie(1, 99, "2026-11-01", pull="2026-12-01")], TODAY) == {}


def test_no_copies_or_out_of_rotation_are_skipped():
    cases = [case(1, "outdoor", 1), case(2, "outdoor", 2), case(3, "outdoor", 3)]
    movies = [movie(1, 90, "2026-11-20", copies=0), movie(2, 80, "2026-11-20", rotation=False),
              movie(3, 10, "2026-11-20")]
    assert suggest(cases, movies, TODAY) == {1: 30, 2: 30}   # two cases at most per title; third stays empty


def test_never_uses_more_copies_than_in_stock():
    cases = [case(1, "outdoor", 1), case(2, "outdoor", 2)]
    assert suggest(cases, [movie(1, 90, "2026-11-20", copies=1)], TODAY) == {1: 10}


def test_everyone_gets_a_case_before_anyone_gets_a_second():
    cases = [case(1, "outdoor", 1), case(2, "outdoor", 2), case(3, "outdoor", 3)]
    movies = [movie(1, 90, "2026-11-20"), movie(2, 50, "2026-11-20")]
    assert suggest(cases, movies, TODAY) == {1: 10, 2: 20, 3: 10}


def test_cases_per_title_is_a_setting():
    cases = [case(n, "outdoor", n) for n in (1, 2, 3)]
    movies = [movie(1, 90, "2026-11-20")]
    assert suggest(cases, movies, TODAY) == {1: 10, 2: 10}
    config.save(max_cases_per_title=3)
    assert suggest(cases, movies, TODAY) == {1: 10, 2: 10, 3: 10}


def test_inside_cases_fall_back_to_what_is_playing():
    cases = [case(1, "inside", 1, 5.0), case(2, "inside", 2, 4.0), case(3, "inside", 3, 3.0)]
    movies = [movie(1, 70, "2026-12-15", copies=1), movie(2, 60, "2026-11-20")]
    assert suggest(cases, movies, TODAY) == {1: 20, 2: 10, 3: 20}       # the 5-star case takes the released title


def test_copies_are_shared_between_areas():
    cases = [case(1, "outdoor", 1), case(2, "inside", 1)]
    assert suggest(cases, [movie(1, 90, "2026-11-20", copies=1)], TODAY) == {1: 10}


def test_picks_the_variant_with_the_most_copies():
    two_variants = {"id": 1, "popularity": 50, "release_date": "2026-11-20", "pull_date": None,
                    "variants": [{"id": 11, "copies": 2, "in_rotation": True},
                                 {"id": 12, "copies": 6, "in_rotation": True}]}
    assert suggest([case(1, "outdoor", 1)], [two_variants], TODAY) == {1: 12}


def test_five_star_inside_cases_only_take_released_titles():
    cases = [case(1, "inside", 1, 5.0), case(2, "inside", 2, 4.0)]
    movies = [movie(1, 100, "2026-12-15"), movie(2, 10, "2026-11-20")]       # 1 is coming soon, 2 is showing
    assert suggest(cases, movies, TODAY) == {1: 20, 2: 10}


def test_a_five_star_case_stays_empty_when_nothing_has_been_released():
    cases = [case(1, "inside", 1, 5.0), case(2, "inside", 2, 3.0)]
    movies = [movie(1, 100, "2026-12-15"), movie(2, 50, "2026-12-20")]
    assert suggest(cases, movies, TODAY) == {2: 10}


def test_unreleased_titles_never_reach_outdoor_cases_or_five_star_cases():
    cases = [case(1, "outdoor", 1), case(2, "outdoor", 2), case(3, "inside", 1, 5.0), case(4, "inside", 2, 5.0), case(5, "inside", 3, 2.0)]
    movies = [movie(1, 90, "2026-12-15"), movie(2, 80, "2027-03-01"), movie(3, 5, "2026-11-01"), movie(4, 60, "2026-12-01", pull="2026-12-04")]
    result = suggest(cases, movies, TODAY)
    unreleased = {10, 20}
    for case_id in (1, 2, 3, 4):
        assert result.get(case_id) not in unreleased
    assert result[5] in unreleased | {30}


def test_only_a_rating_of_exactly_five_is_restricted_to_released_titles():
    cases = [case(1, "inside", 1, 4.5)]
    movies = [movie(1, 100, "2026-12-15")]
    assert suggest(cases, movies, TODAY) == {1: 10}                     # 4.5 stars may show a coming-soon title
