import pytest

from placement_agent.factcheck import extract_numbers, unsupported


def nums(text):
    return [(str(n.value), n.unit, n.approx, n.plus) for n in extract_numbers(text)]


def test_extracts_value_unit_and_qualifiers():
    assert nums("Cut spend by ~35% for 1,200+ users in 3x less time, saving Rs 4.5 lakh and 6 hrs") == [
        ("35", "%", True, False), ("1200", "", False, True), ("3", "x", False, False),
        ("450000.0", "Rs", False, False), ("6", "hr", False, False)]


@pytest.mark.parametrize("text", ["77% to 98%", "77-98%", "77–98%", "77 to 98%", "from 77 to 98 percent"])
def test_ranges_carry_the_unit_to_both_ends(text):
    assert [(str(n.value), n.unit) for n in extract_numbers(text)] == [("77", "%"), ("98", "%")]


def test_range_shares_scale_currency_and_approximation():
    assert nums("Rs 5-10K") == [("5000", "Rs", False, False), ("10000", "Rs", False, False)]
    assert [n.approx for n in extract_numbers("~2 to 3 hrs")] == [True, True]


@pytest.mark.parametrize("draft, source", [
    ("Raised precision from 77% to 98%", "lifted precision from 77% to 98%"),
    ("Raised precision 77-98%", "lifted precision from 77% to 98%"),
    ("Saved ~35% of spend", "cut spend by 35%"),            # adding "~" weakens the claim
    ("Saved about 35% of spend", "cut spend by ~35%"),
    ("Served 1,20,000 users", "served 120,000 users"),     # Indian and Western separators
    ("Served 120K users", "served 1,20,000 users"),
    ("Raised Rs 4.5 lakh", "raised Rs 450,000"),
    ("Grew sign-ups 2x", "doubled sign-ups"),
    ("Mentored three juniors", "mentored 3 juniors"),
    ("Used by 1,200 students", "used by 1,200+ students"),  # dropping "+" understates, which is fine
    ("Ran a 3-month pilot", "ran a 3 month pilot"),
    ("Led a 10-week project", "project ran for 10 weeks"),
    ("Scored 8.5 CGPA", "CGPA 8.50"),
    ("Launched in Q3", "launched in Q3 2025"),
])
def test_supported_numbers_pass(draft, source):
    assert unsupported(draft, source) == []


@pytest.mark.parametrize("draft, source, bad", [
    ("Cut spend by 45%", "cut spend by 35%", ["45%"]),                  # invented / changed
    ("Cut spend by 35%", "cut spend by ~35%", ["35%"]),                 # drops the approximation
    ("Used by 1,200+ students", "used by 1,200 students", ["1,200+"]),  # adds "+"
    ("Cut 35 hours", "cut spend by 35%", ["35 hours"]),                 # same value, other unit
    ("Lifted precision from 70% to 98%", "lifted precision from 77% to 98%", ["70%"]),
    ("Lifted precision 70-98%", "lifted precision from 77% to 98%", ["70%"]),
    ("Grew sign-ups 3x", "doubled sign-ups", ["3x"]),
    ("Saved Rs 5 lakh", "saved Rs 4.5 lakh", ["Rs 5 lakh"]),
    ("Led a team of five", "led a team of 4", ["five"]),
    ("Launched in Q4", "launched in Q3", ["Q4"]),
])
def test_unsupported_numbers_are_returned(draft, source, bad):
    assert unsupported(draft, source) == bad


def test_dropping_a_number_is_allowed():
    assert unsupported("Built a churn model that lifted campaign precision",
                       "Built a churn model that lifted campaign precision from 77% to 98%") == []


def test_number_may_come_from_any_of_the_given_sources():
    sources = ["Ran 3 A/B tests.", "Raised completion by 18%."]
    assert unsupported("Ran 3 A/B tests that raised completion 18%", sources) == []
    assert unsupported("Ran 4 A/B tests that raised completion 18%", sources) == ["4"]


def test_plain_words_are_not_numbers():
    assert [n.text for n in extract_numbers("One of the A/B team leads; often onsite")] == []
    assert nums("Hired 2 HR interns") == [("2", "", False, False)]  # "HR" is not hours
