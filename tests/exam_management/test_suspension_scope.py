"""
Regular classes: suspended for everyone, suspended for some semesters only, or running.

  * "regular classes are suspended"            -> nobody teaches: the timetable is not consulted
  * "5th sem classes are suspended"            -> only semester-5 classes stop; teachers of other classes still teach
  * "5th sem classes are not suspended"        -> semester 5 keeps teaching
  * "regular classes are not suspended"        -> every class teaches: teachers in the timetable are busy

Everything is generated - no real class, person or timetable layout is baked in.
"""
from dataclasses import replace
from datetime import date

import pytest

from exam_management.chat_handler import ExamManagementHandler
from exam_management.providers import ProjectClasses, ProjectTimetable
from exam_management.understanding import read_suspension
from tests.exam_management import dataset as ds
from tests.exam_management.conftest import FAST, World

CS = "COMPUTER SCIENCE AND ENGG."


@pytest.mark.parametrize("text,expected", [
    ("regular classes are suspended", [(True, [], True)]),
    ("regular classes are not suspended", [(False, [], True)]),
    ("5th sem classes are suspended", [(True, [5], False)]),
    ("3rd semester classes are suspended", [(True, [3], False)]),
    ("classes of 5th and 7th semester are suspended", [(True, [5, 7], False)]),
    ("classes are suspended for 5th sem", [(True, [5], False)]),
    ("no classes for 5th and 7th sem", [(True, [5, 7], False)]),
    ("5th sem classes are not suspended", [(False, [5], False)]),
    ("regular classes are not suspended but 3rd sem classes are suspended", [(False, [], True), (True, [3], False)]),
    ("exam for 5th sem and regular classes are suspended", [(True, [], True)]),      # "regular" = everything
    ("i want 10 classrooms and in each classroom 2 faculties", []),                  # "classroom" is not "class"
    ("regular classes are not suspended and faculty count less then 20", [(False, [], True)]),
])
def test_each_statement_is_tied_to_the_semesters_in_its_own_phrase(text, expected):
    got = [(x.suspended, x.sems, x.is_global) for x in read_suspension(text)]
    assert got == expected


class FakeModel:
    """The surface of the project's TimetableModel that the exam engine reads."""

    def __init__(self, events, slots):
        self.events = events
        self.slot_info = slots
        self.cell_events = {}
        self.busy = {}
        for e in events:
            self.cell_events.setdefault((e["day"], e["slot"]), []).append(e)
            self.busy.setdefault((e["day"], e["slot"]), set()).add(e["teacher"])
        self.faculty_set = {e["teacher"] for e in events}

    def busy_faculty(self, day, slot):
        return set(self.busy.get((day, slot), set()))

    def slots_overlapping(self, s, e):
        return [k for k, v in self.slot_info.items() if min(v["end"], e) - max(v["start"], s) >= 1]


SLOTS = {1: {"start": 495, "end": 555}, 2: {"start": 555, "end": 615}, 3: {"start": 615, "end": 675},
         4: {"start": 675, "end": 735}}


@pytest.fixture
def college(tmp_path):
    rows = ds.roster(8, depts=[CS])
    names = [n for n, d in rows]
    tt = lambda n: "Dr. " + n.title()
    events = []
    # first two teach a SEMESTER 5 class, next two a SEMESTER 3 class, one teaches one of each, the rest never teach
    for n in names[:2]:
        events.append({"teacher": tt(n), "day": "tuesday", "slot": 2, "class_name": "5CS-A"})
    for n in names[2:4]:
        events.append({"teacher": tt(n), "day": "tuesday", "slot": 2, "class_name": "3CS-A"})
    events.append({"teacher": tt(names[4]), "day": "tuesday", "slot": 2, "class_name": "5CS-B"})
    events.append({"teacher": tt(names[4]), "day": "tuesday", "slot": 3, "class_name": "3CS-B"})
    for n in names[5:]:
        events.append({"teacher": tt(n), "day": "tuesday", "slot": 4, "class_name": "3CS-A"})     # after the exam
    model = FakeModel(events, SLOTS)
    w = World(tmp_path / "s.db", rows, settings=replace(FAST, own_all_allocation_requests=True),
              timetable=ProjectTimetable(lambda: model))
    h = ExamManagementHandler(w.svc, lambda: date(2026, 12, 7), catalog=ProjectClasses(lambda: model))
    return h, names


BASE = "assign exam duty on 8/12/26 from 9 to 11 only cs faculties 2 classrooms 2 faculties in each classroom "


def free_people(college, phrase):
    h, names = college
    h.handle(BASE + phrase)
    sid = h.svc.repo.allocation(h._latest_alloc()["id"])["session_id"]
    m = h.svc.eligibility.evaluate(sid)
    return {f["name"] for f in m.faculty if m.eligible_slots(f["id"])}, h, names


def test_all_classes_suspended_means_nobody_is_teaching(college):
    free, h, names = free_people(college, "regular classes are suspended")
    assert free == set(names)


def test_classes_running_means_everyone_in_the_timetable_is_busy(college):
    free, h, names = free_people(college, "regular classes are not suspended")
    assert free == set(names[5:])                      # only the three who do not teach during the exam


def test_only_the_named_semester_stops_teaching(college):
    free, h, names = free_people(college, "5th sem classes are suspended")
    # semester-5 teachers are free; semester-3 teachers still teach; the person with a semester-3 class too stays busy
    assert free == set(names[:2]) | set(names[5:])
    sid = h.svc.repo.allocation(h._latest_alloc()["id"])["session_id"]
    assert len(h.svc.repo.session(sid)["options"]["suspended_classes"]) == 2          # 5CS-A and 5CS-B


def test_two_semesters_named_together(college):
    free, h, names = free_people(college, "classes of 3rd and 5th semester are suspended")
    assert free == set(names)                           # every class that teaches in this window belongs to one of them


def test_a_semester_that_continues_is_not_suspended(college):
    free, h, names = free_people(college, "5th sem classes are not suspended")
    assert free == set(names[5:])


def test_general_and_scoped_statements_can_be_combined(college):
    free, h, names = free_people(college, "regular classes are not suspended but 3rd sem classes are suspended")
    assert free == set(names[2:4]) | set(names[5:])