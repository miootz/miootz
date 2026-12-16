"""Automatic player attributes from completed matches with usable evidence."""

from collections import Counter, defaultdict
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.json_column import loads_int_list
from app.models.match import MatchSubstitution, MeetupMatch
from app.models.match_goal import MatchGoal
from app.models.meetup import Meetup
from app.models.user import User
from app.services.rating_windows import meetup_end_time, utc_now


def pace_and_dribbling(user: User) -> dict[str, float]:
    return {
        "pac": user.pac if user.pac is not None else 3.0,
        "dri": user.dri if user.dri is not None else 3.0,
    }


def empty_player_attributes() -> dict:
    return {
        "sho": {"score": None, "count": 0, "sample": 0, "meetups": 0},
        "pas": {"score": None, "count": 0, "sample": 0, "meetups": 0, "total_goals": 0},
        "def": {"score": None, "count": 0, "sample": 0, "meetups": 0},
    }


def effective_player_attributes(user: User, evidence: dict | None) -> dict:
    """Apply manual overrides without modifying the recorded match evidence."""
    attributes = evidence.copy() if evidence else empty_player_attributes()
    for key in ("sho", "pas", "def"):
        override = getattr(user, f"{key}_override")
        if override is not None:
            attributes[key] = {**attributes[key], "score": override, "overridden": True}
    return attributes


def _score(rate: float, middle: float, top: float) -> float:
    if rate <= middle:
        value = 1 + 2 * rate / middle
    else:
        value = 3 + 2 * (rate - middle) / (top - middle)
    return round(max(1.0, min(5.0, value)), 1)


async def load_player_attributes(
    db: AsyncSession, *, year: int | None = None
) -> dict[int, dict]:
    """Return attribute scores and raw evidence for each participating player."""
    now = utc_now()
    meetup_query = select(Meetup).where(
        Meetup.skipped.is_(False), Meetup.start_time <= now
    )
    if year is not None:
        meetup_query = meetup_query.where(
            Meetup.start_time >= datetime(year, 1, 1),
            Meetup.start_time <= datetime(year, 12, 31, 23, 59, 59, 999999),
        )
    meetups = {
        meetup.id: meetup
        for meetup in await db.scalars(meetup_query)
        if meetup_end_time(meetup) <= now
    }
    if not meetups:
        return {}

    matches = list(
        await db.scalars(
            select(MeetupMatch).where(
                MeetupMatch.meetup_id.in_(meetups), MeetupMatch.status == "completed"
            )
        )
    )
    if not matches:
        return {}

    match_ids = [match.id for match in matches]
    goals_by_match: dict[int, list[MatchGoal]] = defaultdict(list)
    for goal in await db.scalars(
        select(MatchGoal).where(
            MatchGoal.match_id.in_(match_ids), MatchGoal.deleted_at.is_(None)
        )
    ):
        goals_by_match[goal.match_id].append(goal)
    subbed = set(
        await db.scalars(
            select(MatchSubstitution.match_id).where(
                MatchSubstitution.match_id.in_(match_ids),
                MatchSubstitution.clock_secs.is_not(None),
            )
        )
    )

    return combine_attribute_evidence(
        meetups,
        attribute_evidence_by_meetup(matches, goals_by_match, subbed),
    )


def attribute_evidence_by_meetup(
    matches: list[MeetupMatch], goals_by_match: dict[int, list[MatchGoal]], subbed: set[int]
) -> dict[int, dict]:
    """Unweighted match evidence, reusable across scopes and as-of dates."""
    evidence: dict[int, dict] = defaultdict(dict)
    for match in matches:
        if match.id in subbed:
            continue
        goals = goals_by_match.get(match.id, [])
        totals = Counter(goal.team for goal in goals)
        reconciled = (
            totals["a"] == match.score_a
            and totals["b"] == match.score_b
            and len(goals) == match.score_a + match.score_b
        )
        for side in ("a", "b"):
            roster = set(
                loads_int_list(
                    match.team_a_users if side == "a" else match.team_b_users
                )
            )
            conceded = match.score_b if side == "a" else match.score_a
            open_play = [
                goal
                for goal in goals
                if goal.team == side and not goal.is_own_goal and not goal.is_penalty
            ]
            scorers = Counter(goal.scorer_id for goal in open_play)
            assisters = Counter(
                goal.assist_id for goal in open_play if goal.assist_id is not None
            )
            known_goals = sum(assisters.values())
            for user_id in roster:
                attrs = evidence[match.meetup_id].setdefault(str(user_id), empty_player_attributes())
                defence = attrs["def"]
                defence["sample"] += 1
                defence["count"] += int(conceded == 0)
                if not reconciled:
                    continue
                if all(goal.scorer_id is not None for goal in open_play):
                    shooting = attrs["sho"]
                    shooting["sample"] += 1
                    shooting["count"] += scorers[user_id]

                passing = attrs["pas"]
                passing["sample"] += known_goals
                passing["count"] += assisters[user_id]
                passing["total_goals"] += len(open_play)

    return evidence


_ZERO_STREAK_THRESHOLD = 3
_ZERO_PENALTY_STEP = 0.1
_ZERO_PENALTY_CAP = 0.4
_PRIORS = {"sho": (1.2, 4), "def": (2, 8), "pas": (3, 15)}
_BANDS = {"sho": (0.30, 0.85), "def": (0.25, 0.70), "pas": (0.20, 0.45)}
_UNITS = {"sho": "goal", "pas": "assist", "def": "clean sheet"}


def _attribute_note(key: str, last: int, last3: int, streak: int, has_score: bool) -> str:
    unit = _UNITS[key]
    if not has_score:
        return "insufficient evidence"
    if last > 0:
        plural = unit if last == 1 else unit + "s"
        return f"{last} {plural} last meetup, {last3} total last 3 meetups"
    if streak >= _ZERO_STREAK_THRESHOLD:
        return f"zero {unit}s in last {streak} meetups"
    return f"no {unit}s in last {streak} meetup{'s' if streak > 1 else ''}"


def combine_attribute_evidence(meetups: dict[int, Meetup], evidence: dict[int, dict]) -> dict[int, dict]:
    """Score attributes from non-zero match evidence; isolated blanks do not move
    the score, but three consecutive zero meetups apply a growing penalty."""
    if not meetups:
        return {}
    as_of = max(meetup_end_time(meetup) for meetup in meetups.values())
    chronological = sorted(meetups, key=lambda mid: meetup_end_time(meetups[mid]))
    result: dict[int, dict] = {}
    weighted: dict[int, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    streaks: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    per_mid: dict[int, dict[str, dict[int, int]]] = defaultdict(lambda: defaultdict(dict))
    for mid in chronological:
        players = evidence.get(mid)
        if not players:
            continue
        age_days = (as_of - meetup_end_time(meetups[mid])).total_seconds() / 86400
        for user_id, row in players.items():
            uid = int(user_id)
            attrs = result.setdefault(uid, empty_player_attributes())
            for key in ("sho", "pas", "def"):
                value = row[key]["count"]
                per_mid[uid][key][mid] = value
                if value > 0:
                    streaks[uid][key] = 0
                    weight = 0.5 ** (age_days / (42 if key == "pas" else 21))
                    weighted[uid][key + "_num"] += weight * value
                    weighted[uid][key + "_den"] += weight
                    attrs[key]["sample"] += 1
                    attrs[key]["count"] += value
                    attrs[key]["meetups"] += 1
                else:
                    streaks[uid][key] += 1
            attrs["pas"]["total_goals"] += row["pas"]["total_goals"]

    for uid, attrs in result.items():
        for key in ("sho", "pas", "def"):
            recent = sorted(
                per_mid[uid][key].items(),
                key=lambda kv: meetup_end_time(meetups[kv[0]]),
                reverse=True,
            )[:3]
            last = recent[0][1] if recent else 0
            last3 = sum(value for _, value in recent)
            streak = streaks[uid][key]
            if attrs[key]["count"] >= 3 and attrs[key]["meetups"] >= 2:
                prior_num, prior_den = _PRIORS[key]
                score = _score(
                    (weighted[uid][key + "_num"] + prior_num)
                    / (weighted[uid][key + "_den"] + prior_den),
                    *_BANDS[key],
                )
                if streak >= _ZERO_STREAK_THRESHOLD:
                    penalty = min(
                        _ZERO_PENALTY_CAP,
                        _ZERO_PENALTY_STEP * (streak - _ZERO_STREAK_THRESHOLD + 1),
                    )
                    score = max(1.0, score - penalty)
                attrs[key]["score"] = round(score, 1)
            attrs[key]["note"] = _attribute_note(
                key, last, last3, streak, attrs[key]["score"] is not None
            )
    return result
