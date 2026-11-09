"""Authenticated personal workflow controls; never accepts an actor or arbitrary executable node."""
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session
from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.services import automation as S


def private(response: Response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Vary'] = 'Cookie, Authorization'


router = APIRouter(prefix='/api/v1/automation', tags=['automation'], dependencies=[Depends(private)])


class ConfigureIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool
    expected_version: int = Field(ge=0)


class RunIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(ge=1)


@router.get('/templates')
def templates(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.configuration(db, user)


@router.put('/templates/{template}')
def configure(template: str, body: ConfigureIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.configure(db, user, template, body.enabled, body.expected_version)


@router.post('/templates/{template}/run')
def run(template: str, body: RunIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.scan(db, user, template, expected_version=body.expected_version)


@router.get('/templates/{template}/flow')
def flow(template: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """T-20 workflow canvas: this account's runs (counts only) and its follow-ups by stage, re-authorized."""
    return S.flow(db, user, template)


@router.get('/followups')
def followups(after: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
              user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.followups(db, user, after=after, limit=limit)
