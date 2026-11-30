"""Rules for recording that a hire has ended, because the candidate resigned or the employer let them go."""
from datetime import date, timedelta

# One day either side absorbs the gap between the viewer's calendar and the server's UTC date.
CLOCK_SLACK = timedelta(days=1)


def last_day_problem(last_day: date, hired_on: date, today: date) -> str | None:
    """Why a last working day cannot be recorded, or None when it falls between the hire and today."""
    if last_day > today + CLOCK_SLACK:
        return "The last working day cannot be in the future"
    if last_day < hired_on - CLOCK_SLACK:
        return "The last working day cannot be before the hire date"
    return None
