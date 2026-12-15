"""
Regression: a teacher who is busy in the timetable must never be given invigilation, and a free teacher must not be
overlooked, however the timetable and the directory spell the name.

Everything is GENERATED - no real person, department, file name or timetable layout is baked in.

What went wrong in the field (all three covered below):
  * the timetable spelled a person differently from the directory ("Dr. Jon Smyth" vs "JOHN SMITH"), so the engine
    believed he had no timetable at all and - under the fill-if-short fallback - even assigned him in his own class time;
  * the production timetable adapter asked the model for "Tuesday" while the model keys days in lower case, so NOBODY was
    ever reported busy;
  * a class running until 9:15 was ignored for a 9:00 exam because only "at least half overlap" counted.
"""
from dataclasses import replace
from datetime import date

import pytest

from exam_management.chat_handler import ExamManagementHandler
from exam_management.name_matching import NameIndex, score, tokens_of
from exam_management.providers import ProjectTimetable
from tests.exam_management import dataset as ds
from tests.exam_management.conftest import FAST, World

TITLES = ["dr", "mr", "ms", "mrs", "prof"]


def idx(people, tt=()):
    return NameIndex(list(enumerate(people, 1)), tt, TITLES)


# ----------------------------------------------------------------------------------------------- the matcher
@pytest.mark.parametrize("timetable,roster", [
    ("Dr. Jonathon Smyth", "JONATHAN SMITH"),             # typo inside a word
    ("Ms. Anna Brwn", "ANNA BROWN"),
    ("Mr. Ravi Dsouza", "RAVI KUMAR DSOUZA"),              # middle name dropped
    ("Rao Anil", "ANIL KUMAR RAO"),                        # words reordered
    ("Dr. Jay Prakash Nair", "JAYPRAKASH NAIR"),           # a space inside a first name
    ("Dr. S. Mark Allen Roy", "MARK ALLEN ROY"),           # a stray initial
    ("Ms. Aanya Verma", "ANYA VERMA"),                     # doubled vowel
])
def test_the_same_person_in_two_spellings_is_one_person(timetable, roster):
    ids, how = idx([roster, "SOMEONE ELSE ENTIRELY", "ANOTHER PERSON"]).resolve(timetable)
    assert ids == {1} and how in ("exact", "fuzzy")


@pytest.mark.parametrize("a,b", [
    ("Ms. Neha Rao", "SNEHA RAO"),                         # different first name
    ("Mr. Amit Kumar", "AMIT KUMAWAT"),                    # different surname that shares a prefix
    ("Dr. Nilam", "NILAM KUMARI"),                         # a single word is only ever matched exactly
    ("Ms. Pooja Jain", "POOJA GUPTA"),
])
def test_different_people_are_not_merged(a, b):
    assert idx([b, "FILLER PERSON ONE"]).ids_for(a) == set()


def test_a_name_that_matches_exactly_is_never_stolen_by_a_fuzzy_neighbour():
    people = ["ANNA BROWN", "ANNA BROWNE"]
    i = idx(people, ["Ms. Anna Brown", "Ms. Anna Browne"])
    assert i.ids_for("Ms. Anna Brown") == {1} and i.ids_for("Ms. Anna Browne") == {2}


def test_an_ambiguous_spelling_returns_every_candidate_so_all_of_them_count_as_busy():
    i = idx(["ROHAN MEHTA SINGH", "ROHAN MEHTA VERMA", "UNRELATED PERSON"])
    ids, how = i.resolve("Dr. Rohan Mehta")
    assert how == "ambiguous" and ids == {1, 2}


def test_titles_digits_and_parentheticals_are_handled():
    assert tokens_of("Dr. POOJA JAIN (EC 137)", TITLES) == ["pooja", "jain"]
    assert tokens_of("Person001 Surname001", TITLES) == ["person001", "surname001"]
    assert score(["person001", "surname001"], ["person002", "surname002"]) == 0.0


def test_thresholds_are_settings_not_constants():
    strict = NameIndex([(1, "JOHN SMITH")], ["Dr. Jon Smyth"], TITLES, threshold=0.999)
    assert strict.ids_for("Dr. Jon Smyth") == set()


# ------------------------------------------------------------------- the production timetable adapter
class FakeModel:
    """Looks like the project's TimetableModel: LOWER-CASE day keys, periods with start/end minutes."""

    def __init__(self, busy, slots=None):
        self.slot_info = slots or {1: {"start": 495, "end": 555}, 2: {"start": 555, "end": 615},
                                   3: {"start": 615, "end": 675}, 4: {"start": 675, "end": 735}}
        self.busy = busy
        self.faculty_set = {n for v in busy.values() for n in v}
        self.cell_events = {}

    def busy_faculty(self, day, slot):
        return set(self.busy.get((day, slot), set()))          # exact key, like the real model

    def slots_overlapping(self, s, e):                          # the chat-question rule: at least half of a period
        return [k for k, v in self.slot_info.items() if min(v["end"], e) - max(v["start"], s) >= (v["end"] - v["start"]) / 2]


TUESDAY = date(2026, 12, 8)


def test_busy_lookup_finds_people_whatever_the_day_name_case():
    model = FakeModel({("tuesday", 3): {"Dr. A Teacher"}})
    assert "Dr. A Teacher" in ProjectTimetable(lambda: model).busy(TUESDAY, "10:30", "11:00")


def test_a_class_that_overlaps_the_start_of_the_exam_is_a_clash_even_by_fifteen_minutes():
    # period 1 runs 8:15-9:15; the exam starts at 9:00
    model = FakeModel({("tuesday", 1): {"Early Teacher"}})
    assert "Early Teacher" in ProjectTimetable(lambda: model).busy(TUESDAY, "09:00", "11:00")
    assert "Early Teacher" not in ProjectTimetable(lambda: model).busy(TUESDAY, "09:15", "11:00")   # merely touching
    assert "Early Teacher" not in ProjectTimetable(lambda: model, 0, 30).busy(TUESDAY, "09:00", "11:00")  # setting: 30 min


# ----------------------------------------------------------------------- end to end, shaped like the field case
CS = "COMPUTER SCIENCE AND ENGG."


class ModelTimetable(ProjectTimetable):
    pass


@pytest.fixture
def college(tmp_path):
    """Directory spellings are upper-case; the timetable uses titles and a few typos."""
    rows = ds.roster(10, depts=[CS, "MECHANICAL ENGG."])
    cs = [n for n, d in rows if d == CS]
    # timetable spellings: exact (with a title) for most, a typo for the person who will be BUSY
    busy_person = cs[0]
    typo = "Dr. " + busy_person.title().replace("e", "ee", 1)
    tt_names = {n: "Dr. " + n.title() for n in cs[1:]}
    tt_names[busy_person] = typo
    model = FakeModel({("tuesday", 1): {typo}, ("tuesday", 3): {typo}, ("tuesday", 6): {typo}},
                      {1: {"start": 495, "end": 555}, 2: {"start": 555, "end": 615}, 3: {"start": 615, "end": 675},
                       4: {"start": 675, "end": 735}, 5: {"start": 735, "end": 795}, 6: {"start": 795, "end": 855}})
    model.faculty_set = set(tt_names.values())
    w = World(tmp_path / "c.db", rows, settings=replace(FAST, own_all_allocation_requests=True),
              timetable=ProjectTimetable(lambda: model))
    h = ExamManagementHandler(w.svc, lambda: date(2026, 12, 7))
    return h, busy_person, cs


def test_a_busy_teacher_with_a_variant_spelling_is_never_assigned_and_free_ones_are(college):
    h, busy_person, cs = college
    h.handle("assign exam duty on 8/12/26 from 9 to 11 and 1 to 3 assign only cs faculties "
             "and no teacher in both the slot i want 2 classrooms and in each classroom 2 faculties "
             "and regular classes are not suspended")
    aid = h._latest_alloc()["id"]
    assigned = {d["faculty"] for d in h.svc.repo.duties(aid)}
    assert busy_person not in assigned                         # he teaches during both shifts
    assert len(assigned) == 8                                  # 2 rooms x 2 invigilators x 2 shifts, nobody twice...
    assert assigned <= set(cs) - {busy_person}
    checks = {c["check"]: c["status"] for c in h.last_dashboard["validation"]}
    assert checks["Teaching timetable conflicts"] == "Passed"  # ...and every one of them was checked


def test_sync_never_blanks_a_department_or_switches_off_a_roster_person(tmp_path):
    from exam_management.providers import StaticDirectory
    from exam_management.service import ExamService
    rows = ds.roster(4, depts=[CS])
    w = World(tmp_path / "s.db", rows)
    repo = w.svc.repo
    # emulate people imported from a directory file: they carry an employee code and an import source
    repo.conn.execute("UPDATE exm_faculty SET employee_code='E'||id, source='import:1'")
    repo.conn.commit()
    person = repo.faculty_all()[0]
    # a timetable sync that knows the person's name but NOT their department
    repo.sync_faculty([(person["name"], "")], source="roster", deactivate_missing=True)
    after = repo.faculty_all()
    assert len(after) == 4 and {f["name"]: f["department"] for f in after}[person["name"]] == CS
    # a sync that does not list anyone must not deactivate roster people either
    repo.sync_faculty([], source="roster", deactivate_missing=True)
    assert len(repo.faculty_all()) == 4