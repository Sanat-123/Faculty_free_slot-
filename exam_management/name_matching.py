"""
Matching a TIMETABLE teacher name to a DIRECTORY person.

The same human is spelled differently in the two files ("Dr. Jon Smyth" / "JOHN SMITH",
"Ms. Anya Brwn" / "ANYA BROWNE", "Mr. Ravi Dsoza" / "RAVI KUMAR DSOZA", "Quin Tomas" / "TOMAS KUMAR QUIN",
"Dr. Zed Prakash Wyn" / "ZEDPRAKASH WYN").  Exact comparison therefore leaves real people looking as if they have no
timetable - and a person who teaches at 10:15 gets invigilation at 10:00.

Nothing here knows a name, a department or a file: titles come from the project's column configuration, the two
thresholds from ExamSettings.  The rules are deliberately conservative:

  * a name that EXACTLY matches (after removing titles) a person is never fuzzy-matched to anyone else;
  * a person who already has an exact match elsewhere in the timetable is not offered to a different spelling;
  * single-word names are matched exactly only;
  * the best candidate must clear `threshold` AND beat the runner-up by `margin`; otherwise the name is AMBIGUOUS and
    every plausible person is treated as possibly the one (so they count as busy - never risk a clash).
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:                                                  # rapidfuzz is a project dependency
    from rapidfuzz.distance import JaroWinkler
    _jw = lambda a, b: JaroWinkler.similarity(a, b)
except Exception:                                     # pragma: no cover - plain-python fallback
    from difflib import SequenceMatcher
    _jw = lambda a, b: SequenceMatcher(None, a, b).ratio()


def tokens_of(name: str, titles: Sequence[str] = ()) -> List[str]:
    """Lower-case word tokens of a person name without titles, initials-with-dots kept, '(EC 137)' notes dropped."""
    text = re.sub(r"\([^)]*\)", " ", str(name or "")).lower()
    skip = {t.lower().strip(".") for t in titles}
    out = [t for t in re.findall(r"[a-z0-9]+", text) if t not in skip]
    return out


def _token_sim(a: str, b: str, token_floor: float) -> float:
    if a == b:
        return 1.0
    if len(a) == 1 or len(b) == 1:                    # an initial
        return 0.9 if a[0] == b[0] else 0.0
    if any(c.isdigit() for c in a + b):               # codes and numbers must match exactly
        return 0.0
    if len(a) < 4 or len(b) < 4 or a[0] != b[0]:      # short words / different first letter: no typo tolerance
        return 0.0
    if abs(len(a) - len(b)) > 1:                      # a typo changes a word by at most one letter ("kumar" != "kumawat")
        return 0.0
    s = _jw(a, b)
    return s if s >= token_floor else 0.0


def score(a: List[str], b: List[str], token_floor: float = 0.86) -> float:
    """0..1 - how confidently two token lists are the same person.  Order-insensitive, typo tolerant, subset aware."""
    if not a or not b:
        return 0.0
    if a == b or sorted(a) == sorted(b):
        return 1.0
    ja, jb = "".join(a), "".join(b)
    if ja == jb or "".join(sorted(a)) == "".join(sorted(b)):          # "ab cd" == "abcd"
        return 0.99
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) == 1:                                # a single word is only ever matched exactly
        return 0.0
    pairs = sorted(((_token_sim(x, y, token_floor), i, j) for i, x in enumerate(short) for j, y in enumerate(long_)),
                   reverse=True)
    used_s, used_l, sims = set(), set(), []
    for s, i, j in pairs:
        if s > 0 and i not in used_s and j not in used_l:
            used_s.add(i); used_l.add(j); sims.append(s)
    if len(used_s) < len(short):                       # every word of the shorter name must be accounted for
        return 0.0
    mean = sum(sims) / len(sims)
    return mean * (0.85 + 0.15 * len(short) / len(long_))


class NameIndex:
    """Resolve timetable spellings to person ids.  Build once per evaluation, then call ids_for(name)."""

    def __init__(self, people: Iterable[Tuple[int, str]], timetable_names: Iterable[str] = (),
                 titles: Sequence[str] = (), aliases: Optional[Dict[str, int]] = None,
                 threshold: float = 0.85, margin: float = 0.04, token_floor: float = 0.86):
        self.titles = list(titles)
        self.threshold, self.margin, self.token_floor = threshold, margin, token_floor
        self.people = [(fid, n) for fid, n in people]
        self.tok: Dict[int, List[str]] = {fid: tokens_of(n, self.titles) for fid, n in self.people}
        self.key = {fid: " ".join(t) for fid, t in self.tok.items()}
        self.by_key: Dict[str, Set[int]] = {}
        for fid, k in self.key.items():
            self.by_key.setdefault(k, set()).add(fid)
        self.aliases = dict(aliases or {})
        self.timetable_names = list(timetable_names)
        # people who already own an EXACT timetable spelling are not candidates for a different (fuzzy) one
        self.claimed: Set[int] = set()
        for n in self.timetable_names:
            k = " ".join(tokens_of(n, self.titles))
            self.claimed |= self.by_key.get(k, set())
            if k in self.aliases:
                self.claimed.add(self.aliases[k])
        self._cache: Dict[str, Tuple[Set[int], str]] = {}

    # ----------------------------------------------------------------------------------------------
    def resolve(self, name: str) -> Tuple[Set[int], str]:
        """(ids, how) with how in: exact | alias | fuzzy | ambiguous | none."""
        if name in self._cache:
            return self._cache[name]
        toks = tokens_of(name, self.titles)
        k = " ".join(toks)
        if k in self.by_key:
            res = (set(self.by_key[k]), "exact")
        elif k in self.aliases:
            res = ({self.aliases[k]}, "alias")
        else:
            cands = []
            for fid, t in self.tok.items():
                if fid in self.claimed:
                    continue
                s = score(toks, t, self.token_floor)
                if s >= self.threshold:
                    cands.append((s, fid))
            cands.sort(reverse=True)
            if not cands:
                res = (set(), "none")
            elif len(cands) == 1 or cands[0][0] - cands[1][0] >= self.margin:
                res = ({cands[0][1]}, "fuzzy")
            else:
                top = cands[0][0]
                res = ({fid for s, fid in cands if top - s < self.margin}, "ambiguous")
        self._cache[name] = res
        return res

    def ids_for(self, name: str) -> Set[int]:
        return set(self.resolve(name)[0])

    def report(self, names: Optional[Iterable[str]] = None) -> Dict[str, List[Tuple[str, str]]]:
        """Group timetable names by how they resolved (for audits and chat messages)."""
        out: Dict[str, List[Tuple[str, str]]] = {"exact": [], "alias": [], "fuzzy": [], "ambiguous": [], "none": []}
        name_of = dict(self.people)
        for n in (names if names is not None else self.timetable_names):
            ids, how = self.resolve(n)
            out[how].append((n, ", ".join(sorted(name_of[i] for i in ids))))
        return out


def build_index(repo, timetable_names: Iterable[str], settings=None, only_roster: bool = False) -> NameIndex:
    """A NameIndex over the ACTIVE faculty of the database (+ confirmed/automatic aliases)."""
    from .importer import load_columns
    titles = load_columns().get("titles", [])
    people = [(f["id"], f["name"]) for f in repo.faculty_all()
              if not only_roster or f.get("employee_code") or str(f.get("source") or "").startswith("import:")]
    aliases = {}
    try:
        aliases = {r["alias_norm"]: r["faculty_id"] for r in repo.conn.execute(
            "SELECT alias_norm, faculty_id FROM exm_faculty_alias WHERE source LIKE 'confirmed%' OR source LIKE 'auto%'")}
    except Exception:
        pass
    return NameIndex(people, timetable_names, titles, aliases,
                     threshold=getattr(settings, "name_match_threshold", 0.85),
                     margin=getattr(settings, "name_match_margin", 0.04),
                     token_floor=getattr(settings, "name_match_token_floor", 0.86))