"""A firm's age or a person's age is not a years-of-experience requirement."""
import pytest

import job_scout as js


@pytest.mark.parametrize("text", ["We have a 50+ year heritage of serving clients.", "Must be at least 18 years old."])
def test_age_phrases_are_not_experience(text):
    assert js.classify_experience("Analyst", text)[0] is None


def test_real_requirement_still_read():
    assert js.classify_experience("Analyst", "Bachelor's degree and 8+ years of experience in finance.")[0] == 8
