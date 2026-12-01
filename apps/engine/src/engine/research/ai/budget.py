from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from engine.db.models import Hypothesis, Review


class AiBudgetExceededError(RuntimeError):
    pass


def month_bounds(now: datetime) -> tuple[datetime, datetime]:
    """Start (inclusive) and end (exclusive) of now's UTC calendar month."""
    start = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        return start, start.replace(year=start.year + 1, month=1)
    return start, start.replace(month=start.month + 1)


def monthly_ai_spend_usd(session: Session, now: datetime) -> Decimal:
    """Generation cost on hypotheses plus review cost on reviews, created in now's UTC month."""
    start, end = month_bounds(now)
    generation = session.scalar(
        select(func.coalesce(func.sum(Hypothesis.ai_cost_usd), 0)).where(
            Hypothesis.created_at >= start, Hypothesis.created_at < end
        )
    )
    review = session.scalar(
        select(func.coalesce(func.sum(Review.ai_cost_usd), 0)).where(
            Review.created_at >= start, Review.created_at < end
        )
    )
    return Decimal(generation or 0) + Decimal(review or 0)


def ensure_budget_available(spent_usd: Decimal, cap_usd: Decimal) -> None:
    """Checked before each call; a single call may still finish slightly over the cap."""
    if spent_usd >= cap_usd:
        raise AiBudgetExceededError(
            f"monthly AI budget exhausted: spent ${spent_usd:.4f} of ${cap_usd:.2f} this UTC"
            " month (raise KROK_AI_MONTHLY_BUDGET_USD deliberately, or wait for next month)"
        )
