"""
Regression: one run-on request carrying several requirements, for a college whose timetable has NO record of the
requested department's faculty.

    "assign exam duty on 8/12/26 from 9 to 11 and 1 to 3 assign only cs faculties and no teacher in both the slot
     i want 10 classrooms and in each classroom 2 faculties and regular classes are not suspended and faculty count
     less then 20"

Failures this guards against (all data-driven - nothing below is specific to this sentence):
  * "faculty count less then N"      silently ignored  -> now a duty-count rule
  * "no teacher in both the slot"    silently ignored  -> now a per-day cap of 1
  * a requirement nobody understood  silently ignored  -> now reported (chat, PDF table, validation)
  * every faculty "Unverified" (no timetable on record) -> empty roster with no way forward
"""
from dataclasses import replace
from datetime import date

import pytest

from exam_management import duty_rules, nlu
from exam_management.chat_handler import ExamManagementHandler
from exam_management.providers import StaticTimetable
from tests.exam_management import dataset as ds
from tests.exam_management.conftest import FAST, World

TODAY = date(2026, 12, 7)
CS = "COMPUTER SCIENCE AND ENGG."
BASE = ("assign exam duty on 8/12/26 from 9 to 11 and 1 to 3 only cs faculties 10 rooms 2 invigilators per room "
        "regular classes continue")


@pytest.mark.parametrize("phrase,per_day,rule", [
    ("no teacher in both the slot and faculty count less then 20", 1, ("lt", 20)),
    ("nobody should be assigned both shifts and faculty with duty count below 15", 1, ("lt", 15)),
    ("a teacher should not do both slots, teachers whose duty total is under 10", 1, ("lt", 10)),
    ("no faculty on both shifts, duty count at most 12", 1, ("lte", 12)),
    ("only one shift per faculty", 1, None),
    # controls: these must NOT turn into a cap or a rule
    ("no more than 2 invigilators per room and two shifts", None, None),
    ("two shifts, both shifts 9 to 11 and 1 to 3", None, None),
])
def test_requirements_are_read_from_any_wording(phrase, per_day, rule):
    req = nlu.parse_exam_request(BASE + " and " + phrase, TODAY)
    got = duty_rules.parse_duty_rules(BASE + " and " + phrase)[0]
    assert req.max_per_day == per_day
    assert ((got.op, got.value) if got else None) == rule


class PartialTimetable(StaticTimetable):
    """Knows other departments' teachers, has NO record of the requested department's faculty."""

    def __init__(self, names):
        super().__init__({})
        self._names = set(names)

    def known_names(self):
        return set(self._names)


def _bot(tmp_path, policy):
    rows = ds.roster(26, depts=[CS, "MECHANICAL ENGG.", "CIVIL ENGG.", "ELECTRICAL ENGG."])
    known = [n for n, d in rows if d != CS]
    w = World(tmp_path / "ro.db", rows,
              settings=replace(FAST, own_all_allocation_requests=True, unverified_faculty_policy=policy),
              timetable=PartialTimetable(known))
    h = ExamManagementHandler(w.svc, lambda: TODAY)
    h.w = w
    return h


@pytest.fixture
def bot(tmp_path):                      # strict institution: never assume a missing timetable means "free"
    return _bot(tmp_path, "exclude")


@pytest.fixture
def lenient_bot(tmp_path):              # default policy: verified faculty first, unverified only if seats stay empty
    return _bot(tmp_path, "fill_if_short")


QUERY = ("assign exam duty on 8/12/26 from 9 to 11 and 1 to 3 assign only cs faculties and no teacher in both the slot "
         "i want 10 classrooms and in each classroom 2 faculties and regular classes are not suspended "
         "and faculty count less then 20")


def test_unverified_dead_end_explains_itself_then_follow_up_fills_the_roster(bot):
    first = bot.handle(QUERY)
    # the old engine said only "Only 0 faculty are eligible" - now it names the real cause and the way out
    assert "26 faculty were left out ONLY because no teaching timetable is on record" in first
    assert "include faculty whose timetable is missing" in first
    rows = {r["item"]: r["value"] for r in bot.last_dashboard["understood"]}
    assert "duty count less than 20" in rows["Duty-count condition"]          # was silently dropped
    assert rows["Duties per day"] == "at most 1 per person"                   # was silently dropped
    # nothing assigned, so nothing may be reported as "Passed"
    vac = {c["check"]: c["status"] for c in bot.last_dashboard["validation"]}
    for name in ("Teaching timetable conflicts", "Existing examination duty conflicts",
                 "Faculty availability (leave, exclusions, unavailability)", "Faculty department restriction"):
        assert vac[name] != "Passed", name

    bot.handle("include faculty whose timetable is missing")
    aid = bot._latest_alloc()["id"]
    duties = bot.svc.repo.duties(aid)
    assert len(duties) == 26                                  # every CS faculty member, one duty each (26 < 40 seats)
    assert len({d["faculty_id"] for d in duties}) == 26       # nobody on both shifts
    assert {d["department"] for d in duties} == {CS}          # only the requested department
    assert len(bot.svc.repo.unfilled(aid)) == 14              # reported, not hidden
    checks = {c["check"]: c for c in bot.last_dashboard["validation"]}
    assert checks["Teaching timetable conflicts"]["status"] == "Not verified"
    assert checks["At most 1 duty per person per day"]["status"] == "Passed"


def test_unsupported_requirement_is_reported_never_dropped(bot):
    req = bot._parse_req(BASE + " and nobody should sit near their own department students", 2026)
    assert any("own department students" in u for u in req.unmapped)
    bot.handle(QUERY + " and nobody should sit near their own department students")
    assert any("NOT UNDERSTOOD" in r["item"] for r in bot.last_dashboard["understood"])
    assert any(c["status"] == "Not verified" and c["check"].startswith("Your condition")
               for c in bot.last_dashboard["validation"])


def test_default_policy_fills_from_the_first_message_and_names_unverified_faculty(lenient_bot):
    lenient_bot.handle(QUERY)                                   # the original question only - no follow-up
    aid = lenient_bot._latest_alloc()["id"]
    duties = lenient_bot.svc.repo.duties(aid)
    assert len(duties) == 26 and len({d["faculty_id"] for d in duties}) == 26
    assert {d["department"] for d in duties} == {CS}
    note = next(r["value"] for r in lenient_bot.last_dashboard["understood"] if r["item"] == "Note"
                and "NOT on record" in r["value"])
    assert all(d["faculty"] in note for d in duties)            # every unverified person is named in the PDF
    checks = {c["check"]: c for c in lenient_bot.last_dashboard["validation"]}
    assert checks["Teaching timetable conflicts"]["status"] == "Not verified"
    assert all(d["faculty"] in checks["Teaching timetable conflicts"]["detail"] for d in duties)