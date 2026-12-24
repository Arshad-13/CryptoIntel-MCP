"""Order book pressure over the next few seconds."""

from typing import Literal

from pydantic import BaseModel, Field

from ..models import Book

THRESHOLD = 0.5


class ShortTermSignal(BaseModel):
    pair: str
    method: Literal["heuristic"] = "heuristic"
    direction: Literal["up", "down", "neutral"]
    pressure: float = Field(description="-1 to 1: how far the microprice sits from mid, in half-spreads")
    horizon_seconds: float = 2.5
    mid: float
    data_age_seconds: float
    deeplob: dict[str, float] | None = Field(None, description="Model probabilities, when the model is enabled")
    deeplob_status: str
    note: str = "Describes the next few seconds only. The edge is far smaller than trading costs."


def pressure(book: Book) -> float:
    bid, ask = book.bids[0].quantity, book.asks[0].quantity
    return (bid - ask) / (bid + ask) if bid + ask else 0.0


def direction(value: float) -> Literal["up", "down", "neutral"]:
    return "up" if value > THRESHOLD else "down" if value < -THRESHOLD else "neutral"
