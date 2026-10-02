import json

import pytest

from placement_agent.llm import LLMError
from placement_agent.models import Point
from placement_agent.tailor import MAX_CHARS, check_draft, format_result, tailor

JD = "Associate Product Manager. Run A/B tests, write PRDs, use SQL to track funnel metrics."

W1 = Point("W1", "Work experience", "Built a churn model that lifted campaign precision from 77% to 98% and cut spend by ~35%.",
           status="verified")
P1 = Point("P1", "Projects", "Ran 3 A/B tests on sign-up, raising completion by 18%.", status="verified")
DRAFT = Point("D1", "Projects", "Fine-tuned a language model to 91% accuracy on SQL tagging.", status="draft")
SENT = Point("S1", "Projects", "Wrote PRDs for 2 features with 3,000 monthly orders.", status="sent")
REFUTED = Point("R1", "Work experience", "Led a 10-week SQL analytics project.", status="refuted")


class FakeLLM:
    """Answers prompts from a script, in order, and records what it was asked."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def picks(*pairs):
    return json.dumps([{"id": i, "bullet": b} for i, b in pairs])


def test_good_drafts_are_used_as_reworded():
    llm = FakeLLM(picks(("P1", "Ran 3 A/B tests on sign-up flow, lifting completion 18%"),
                        ("W1", "Lifted campaign precision 77% to 98% with a churn model, cutting spend ~35%")))
    result = tailor(JD, [W1, P1], llm)
    assert [(b.point.id, b.reworded) for b in result.bullets] == [("P1", True), ("W1", True)]
    assert result.bullets[0].text == "Ran 3 A/B tests on sign-up flow, lifting completion 18%"
    assert len(llm.prompts) == 1


def test_draft_that_invents_a_number_is_rejected_then_fixed_on_retry():
    llm = FakeLLM(picks(("P1", "Ran 5 A/B tests on sign-up, raising completion by 18%")),
                  "Ran 3 A/B tests on sign-up, raising completion 18%")
    bullet = tailor(JD, [P1], llm).bullets[0]
    assert (bullet.text, bullet.reworded) == ("Ran 3 A/B tests on sign-up, raising completion 18%", True)
    assert bullet.rejected == [("Ran 5 A/B tests on sign-up, raising completion by 18%",
                                "not in the verified point: 5")]
    assert "not in the verified point: 5" in llm.prompts[1]


def test_invented_number_twice_falls_back_to_verified_text():
    llm = FakeLLM(picks(("P1", "Ran 3 A/B tests, raising completion by 25%")),
                  "Ran 3 A/B tests, raising completion by 20%")
    result = tailor(JD, [P1], llm)
    bullet = result.bullets[0]
    assert (bullet.text, bullet.reworded) == (P1.text, False)
    assert [why for _, why in bullet.rejected] == ["not in the verified point: 25%", "not in the verified point: 20%"]
    report = format_result(result)
    assert "P1: fell back to verified text; draft 1: not in the verified point: 25%" in report


def test_draft_that_drops_a_number_is_allowed():
    llm = FakeLLM(picks(("W1", "Built a churn model that lifted campaign precision and cut spend")))
    bullet = tailor(JD, [W1], llm).bullets[0]
    assert bullet.reworded and bullet.rejected == []


def test_over_124_characters_is_rejected_and_falls_back():
    long = "Ran 3 A/B tests on sign-up " + "and iterated on copy " * 6
    assert len(long) > MAX_CHARS
    llm = FakeLLM(picks(("P1", long)), long)
    bullet = tailor(JD, [P1], llm).bullets[0]
    assert (bullet.text, bullet.reworded) == (P1.text, False)
    assert all(f"over the {MAX_CHARS} limit" in why for _, why in bullet.rejected)


def test_exactly_124_characters_is_allowed():
    line = ("Ran 3 A/B tests on sign-up " + "x" * MAX_CHARS)[:MAX_CHARS]
    assert check_draft(line, P1) == ""
    assert "125 characters" in check_draft(line + "y", P1)


def test_only_verified_points_are_offered_or_shipped():
    llm = FakeLLM(picks(("D1", "Fine-tuned a model to 91% accuracy"), ("S1", "Wrote PRDs for 2 features"),
                        ("R1", "Led a 10-week SQL project"), ("P1", "Ran 3 A/B tests on sign-up")))
    result = tailor(JD, [DRAFT, SENT, REFUTED, P1], llm)
    assert [b.point.id for b in result.bullets] == ["P1"]
    for point in (DRAFT, SENT, REFUTED):
        assert point.text not in llm.prompts[0]
        assert any(f"LLM picked {point.id}" in note for note in result.notes)
    assert "3 point(s) not verified yet" in result.notes[0]


def test_no_verified_points_means_no_bullets_and_no_llm_call():
    llm = FakeLLM()
    result = tailor(JD, [DRAFT, SENT], llm)
    assert result.bullets == [] and llm.prompts == []


@pytest.mark.parametrize("answer", [LLMError("claude CLI not installed"), "Sorry, I can't help.", '[{"id": '])
def test_unusable_llm_answer_falls_back_to_verified_text_ranked_by_jd_overlap(answer):
    result = tailor(JD, [W1, P1], FakeLLM(answer))
    assert [(b.point.id, b.text, b.reworded) for b in result.bullets] == [
        ("P1", P1.text, False), ("W1", W1.text, False)]
    assert "LLM pick failed" in result.notes[0]


def test_retry_error_falls_back():
    llm = FakeLLM(picks(("P1", "Ran 4 A/B tests")), LLMError("timed out"))
    bullet = tailor(JD, [P1], llm).bullets[0]
    assert bullet.text == P1.text and bullet.rejected[-1] == ("", "retry failed: timed out")


def test_no_llm_keeps_verified_wording_and_respects_count():
    result = tailor(JD, [W1, P1], None, count=1)
    assert [(b.point.id, b.reworded) for b in result.bullets] == [("P1", False)]


def test_count_limits_bullets_and_duplicates_are_dropped():
    llm = FakeLLM(picks(("P1", "Ran 3 A/B tests"), ("P1", "Ran 3 A/B tests again"), ("W1", "Built a churn model")))
    assert [b.point.id for b in tailor(JD, [W1, P1], llm, count=1).bullets] == ["P1"]


def test_long_verified_text_is_shipped_with_a_warning():
    long_point = Point("L1", "Projects", "Ran 3 A/B tests " + "on the sign-up flow " * 7, status="verified")
    result = tailor(JD, [long_point], FakeLLM(picks(("L1", "Ran 30 A/B tests")), "Ran 30 A/B tests"))
    assert result.bullets[0].text == long_point.text
    assert "shorten the point and get it re-verified" in result.bullets[0].warning


def test_draft_that_adds_a_tool_or_upgrades_the_role_falls_back():
    point = Point("W2", "Work experience", "Helped automate the weekly sales report with SQL, saving 6 hrs a week.",
                  status="verified")
    llm = FakeLLM(picks(("W2", "Led automation of the weekly sales report with SQL, saving 6 hrs a week")),
                  "Automated the weekly sales report in Tableau, saving 6 hrs a week")
    bullet = tailor(JD, [point], llm).bullets[0]
    assert (bullet.text, bullet.reworded) == (point.text, False)
    assert [why for _, why in bullet.rejected] == [
        "names or claims not in the verified point: led (leadership)",
        "names or claims not in the verified point: Tableau"]
    assert "led (leadership)" in llm.prompts[1]  # the retry is told what was wrong


def test_check_draft_reports_numbers_and_claims_together():
    assert check_draft("Led 5 A/B tests in Tableau", P1) == (
        "not in the verified point: 5; names or claims not in the verified point: Tableau, led (leadership)")
