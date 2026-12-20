"""City, region code, country code: a last code that is also a US state code is the country ("Bogota, DC, CO")."""
import pytest

import job_scout as js

F = {"locations_include": [], "locations_exclude": []}


@pytest.mark.parametrize("loc", ["Bogota, DC, CO", "Darmstadt, HE, de", "Khajaguda, TS, in", "Medellin, ANT, CO",
                                 "Tel Aviv, TA, IL", "Panama City, PA, PA ", "Halifax, NS, CA"])
def test_foreign_city_region_country_is_not_us(loc):
    expected = loc.strip() == "Panama City, PA, PA"  # a repeated code is left alone
    assert js._location_ok(loc, F) is expected


@pytest.mark.parametrize("loc", ["Denver, CO", "Denver, CO, US", "Washington, DC, US", "Wilmington, DE", "Boulder, CO, CO",
                                 "Chicago, IL, USA", "Bogota, DC, CO; New York, NY, US"])
def test_us_rows_keep_passing(loc):
    assert js._location_ok(loc, F)
