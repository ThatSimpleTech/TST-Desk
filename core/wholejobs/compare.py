"""The recordings of the same job from two engines, side by side: every difference."""

from __future__ import annotations

import difflib
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from .job import Kind
from .pages import Page, pages
from .run import PARTS
from .steady import Steady
from .taken import Taken
from .unasked import still_at_work, unasked

#: Where, and what.
Difference = tuple[str, str]
#: Letters shown before and after the place where two texts part.
_AROUND = 60


def compare_all(one: Path, other: Path, kinds: Mapping[str, Kind]) -> int:
    """Compare the jobs the two folders hold and print what differs; 1 when anything does.

    *kinds* are the jobs asked for; one that is asked for and not there is told, too.
    """
    differ = 0
    with ProcessPoolExecutor(PARTS) as pool:
        jobs = {
            name: pool.submit(_found, one / name, other / name, kind.may_swap)
            for name, kind in kinds.items()
            if all((folder / name / "job.json").is_file() for folder in (one, other))
        }
        for name, kind in kinds.items():
            if name not in jobs:
                there = [f for f in (one, other) if (f / name / "job.json").is_file()]
                print(f"DIFFERENT  {name}: {f'only in {there[0]}' if there else 'in neither'}")
                differ += 1
                continue
            differ += _tell(name, kind, jobs[name].result()[0], _facts(one, other, name))
    for name, job in jobs.items():
        for told in job.result()[1]:
            print(f"by chance  {name}: {told}")
        if told := _slower(_facts(one, other, name)):
            print(f"SLOWER  {name}: {told}")
    return 1 if differ else 0


def _found(
    one: Path, other: Path, may_swap: Mapping[str, str]
) -> tuple[list[Difference], list[str]]:
    """The differences of one job, and what is told and not judged.

    In a process of its own: a long chat takes a while.
    """
    first, second = Taken(one), Taken(other)
    return list(_compare(first, second, may_swap)), list(still_at_work(first, second))


def _facts(one: Path, other: Path, name: str) -> list[dict[str, Any]]:
    """How the job ended in both runs."""
    return [json.loads((folder / name / "job.json").read_text("utf-8")) for folder in (one, other)]


def _slower(facts: Sequence[Mapping[str, Any]]) -> str:
    """The job's times when one is more than twice the other and at least two seconds longer.

    They are told and not judged: a busy computer makes a job longer, too.
    """
    first, second = (float(f.get("seconds", 0)) for f in facts)
    low, high = sorted((first, second))
    if high <= 2 * low or high < low + 2:
        return ""
    return f"{first:.1f} s in the first, {second:.1f} s in the second"


def _tell(
    name: str, kind: Kind, found: list[Difference], facts: Sequence[Mapping[str, Any]]
) -> bool:
    """Print what differs in one job; whether anything does that is not up to the clock."""
    shown = [bool(f.get("known_fault")) for f in facts]
    chance = kind.by_chance and shown[0] != shown[1] and _of_the_fault(found, shown[0])
    print(f"{'by chance' if chance else 'DIFFERENT' if found else 'same'}  {name}")
    if chance:
        run = "the first" if shown[0] else "the second"
        print(f"    (only in {run} the clock brought out the fault the job is marked with)")
    for told, places in _together(found).items():
        others = f" (also in {', '.join(places[1:])})" if places[1:] else ""
        print(f"    {places[0]}: {told}{others}")
    for swapped, why in kind.may_swap.items() if found else ():
        print(f"    (the place of {swapped} is not compared: {why})")
    return bool(found) and not chance


def _of_the_fault(found: Iterable[Difference], first: bool) -> bool:
    """Whether nothing differs but the verdict and what one window did not get.

    More than that a fault that the clock decides must not explain.
    """
    whole = f"only in {'the second' if first else 'the first'}: "
    return all(
        (place == "the end" and told.startswith(("good: ", "why: ")))
        or (place.startswith("window ") and told.startswith(whole))
        for place, told in found
    )


def recorded(*folders: Path) -> list[str]:
    """The names of the jobs that any of the folders holds."""
    return sorted({path.parent.name for f in folders for path in f.glob("*/job.json")})


def _together(found: Iterable[Difference]) -> dict[str, list[str]]:
    """The same difference told once, with every place it was found in."""
    places: dict[str, dict[str, None]] = {}
    for place, told in found:
        places.setdefault(told, {})[place] = None
    return {told: list(names) for told, names in places.items()}


def compare(one: Path, other: Path, may_swap: Mapping[str, str]) -> Iterator[Difference]:
    """Every difference between two recordings of one job."""
    return _compare(Taken(one), Taken(other), may_swap)


def _compare(first: Taken, second: Taken, may_swap: Mapping[str, str]) -> Iterator[Difference]:
    left, right = pages(first, may_swap), pages(second, may_swap)
    pairs = _Pairs()
    for name in [*left, *(n for n in right if n not in left)]:
        if name not in right or name not in left:
            if left.get(name) or right.get(name):
                yield name, f"only in {'the first' if name in left else 'the second'}"
            continue
        yield from ((name, told) for told in _page(left[name], right[name], pairs))
    yield from unasked(first, second)


class _Pairs:
    """Which made-up value of one run stands for which of the other."""

    def __init__(self) -> None:
        self._there: dict[str, str] = {}
        self._back: dict[str, str] = {}

    def fit(self, one: Steady, other: Steady) -> str:
        """Why two lines of the same form do not say the same, or nothing."""
        for a, b in zip(one.values, other.values, strict=True):
            if self._there.setdefault(a, b) != b or self._back.setdefault(b, a) != a:
                return f"{a} is not the one it was before ({_short(one.text)})"
        return ""


def _page(left: Page, right: Page, pairs: _Pairs) -> Iterator[str]:
    texts = [line.text for line in left], [line.text for line in right]
    steps = (
        [("equal", 0, len(left), 0, len(right))]
        if texts[0] == texts[1]
        else difflib.SequenceMatcher(None, *texts, autojunk=False).get_opcodes()
    )
    for step, a, a_end, b, b_end in steps:
        if step == "equal":
            for one, other in zip(left[a:a_end], right[b:b_end], strict=True):
                if told := pairs.fit(one, other):
                    yield told
            continue
        both = min(a_end - a, b_end - b)
        for one, other in zip(left[a : a + both], right[b : b + both], strict=True):
            yield from _line(one.text, other.text)
        for line in left[a + both : a_end]:
            yield f"only in the first: {_short(line.text)}"
        for line in right[b + both : b_end]:
            yield f"only in the second: {_short(line.text)}"


def _line(one: str, other: str) -> Iterator[str]:
    """Where two lines part: by their fields when both are JSON, else by their letters."""
    try:
        found = list(_values(json.loads(one), json.loads(other), ""))
    except ValueError:
        yield _texts(one, other)
        return
    if found:
        yield from found
    else:
        yield f"the same content in other letters: {_texts(one, other)}"


def _values(one: object, other: object, where: str) -> Iterator[str]:
    if isinstance(one, dict) and isinstance(other, dict):
        for name in [*one, *(n for n in other if n not in one)]:
            place = f"{where}.{name}" if where else str(name)
            if name not in other:
                yield f"{place}: only in the first: {_short(json.dumps(one[name]))}"
            elif name not in one:
                yield f"{place}: only in the second: {_short(json.dumps(other[name]))}"
            else:
                yield from _values(one[name], other[name], place)
    elif isinstance(one, list) and isinstance(other, list) and len(one) == len(other):
        for i, (a, b) in enumerate(zip(one, other, strict=True)):
            yield from _values(a, b, f"{where}[{i}]")
    elif isinstance(one, str) and isinstance(other, str):
        if one != other:
            yield f"{where}: {_texts(one, other)}"
    elif one != other or type(one) is not type(other):
        yield f"{where}: {_short(json.dumps(one))} / {_short(json.dumps(other))}"


def _texts(one: str, other: str) -> str:
    """The place where two texts part, from both."""
    pairs = enumerate(zip(one, other, strict=False))
    at = next((i for i, (a, b) in pairs if a != b), min(len(one), len(other)))
    shown = [repr(text[max(0, at - _AROUND) : at + _AROUND]) for text in (one, other)]
    return f"at letter {at + 1}: {shown[0]} / {shown[1]}"


def _short(text: str, most: int = 4 * _AROUND) -> str:
    text = text.rstrip("\n")
    return text if len(text) <= most else f"{text[:most]}... ({len(text)} letters)"
