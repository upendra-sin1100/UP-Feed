"""Authenticated per-user interests and notification preferences."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .saved import Identity, bearer, current_user, database

router = APIRouter(prefix="/api")
PREFERENCES_TABLE = "upfeed_user_preferences"

ARTICLE_INTEREST_CATEGORIES = (
    "technology",
    "world",
    "science",
    "business",
    "health",
    "sports",
    "entertainment",
    "politics",
    "india",
    "stock-market",
    "gaming",
    "environment",
    "cryptocurrency",
    "automobile",
)
SUPPORTED_INTERESTS = frozenset((*ARTICLE_INTEREST_CATEGORIES, "trending"))


class PreferencesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interests: list[str] = Field(default_factory=list, max_length=15)
    allow_unverified_push: bool = False
    onboarding_complete: bool = True

    @field_validator("interests")
    @classmethod
    def validate_interests(cls, interests: list[str]) -> list[str]:
        if any(interest not in SUPPORTED_INTERESTS for interest in interests):
            raise ValueError("interests contains an unsupported category")
        if len(set(interests)) != len(interests):
            raise ValueError("interests must not contain duplicates")
        return interests


def _default_preferences() -> dict[str, Any]:
    return {
        "interests": [],
        "allow_unverified_push": False,
        "onboarding_complete": False,
    }


@router.get("/preferences")
def get_preferences(user: Identity = Depends(current_user)):
    rows = database(
        "GET",
        PREFERENCES_TABLE,
        user,
        params={
            "select": "interests,allow_unverified_push,onboarding_complete",
            "user_id": f"eq.{user.user_id}",
        },
    )
    return {
        "status": "success",
        "data": rows[0] if rows else _default_preferences(),
    }


@router.put("/preferences")
def update_preferences(
    request: PreferencesRequest,
    user: Identity = Depends(current_user),
):
    payload = {**request.model_dump(), "user_id": user.user_id}
    rows = database(
        "POST",
        PREFERENCES_TABLE,
        user,
        payload=payload,
        params={"on_conflict": "user_id"},
        prefer="resolution=merge-duplicates,return=representation",
    )
    if not rows:
        raise HTTPException(503, "Could not save your preferences. Please try again.")
    return {"status": "success", "data": rows[0]}
