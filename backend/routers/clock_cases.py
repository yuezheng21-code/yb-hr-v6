from datetime import date, datetime
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session
from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.schemas.clock_correction_case import CaseIn, CaseActionIn
from backend.services import clock_correction_cases as S

def private_response(response: Response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Vary'] = 'Cookie, Authorization'


router = APIRouter(prefix='/cases', tags=['clock-cases'], dependencies=[Depends(private_response)])


@router.get('/sites')
def sites(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.sites(db, user)


@router.get('/people')
def people(work_date: date, warehouse_code: str,
           user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.people(db, user, warehouse_code, work_date)


@router.get('')
def cases(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.list_cases(db, user)


@router.get('/context')
def context(employee_id: int, work_date: date, warehouse_code: str,
            end_day_offset: int = Query(0, ge=0, le=1),
            user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.context(db, user, employee_id, work_date, warehouse_code, end_day_offset)


@router.post('')
def create(body: CaseIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.create_case(db, user, body, datetime.now(S.TZ))


@router.get('/{case_id}')
def detail(case_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.get_case(db, user, case_id)


@router.post('/{case_id}/actions')
def action(case_id: int, body: CaseActionIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return S.act(db, user, case_id, body, datetime.now(S.TZ))
