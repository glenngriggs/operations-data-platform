from ops_platform.reference import load_locations, load_role_ids


def test_locations_have_positive_capacity_and_unique_ids():
    locations = load_locations()
    assert locations
    assert len({loc.location_id for loc in locations}) == len(locations)
    assert all(loc.capacity > 0 for loc in locations)


def test_roles_match_the_generator():
    assert load_role_ids() == ["DSP", "HM", "RN"]
