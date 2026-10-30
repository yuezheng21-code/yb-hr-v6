"""Evidence photos (收柜照 / 空柜照 / 车牌照 / 垛口照 / 柜满照 / 破损照).

The PDA compresses the camera picture in the browser and posts it as a data URL; the image is
kept in the database (bytea) so evidence survives redeploys without extra infrastructure.
Photos are uploaded first and attached when the step that requires them is confirmed, so a
step can check server-side that its evidence exists and belongs to it.
"""
from __future__ import annotations

import base64
import binascii
import re

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from main import User, current_user, db_session, require_roles
from ext.common import as_dict, bad
from ext.models import Photo

router = APIRouter(prefix="/api/v2", tags=["wms photos"])

MAX_BYTES = 2_000_000
KINDS = {"gate_in", "seal", "empty", "plate", "dock", "full", "damage", "unplanned", "other"}
_DATA_URL = re.compile(r"^data:(image/(?:jpeg|png|webp));base64,(.+)$", re.S)
_MAGIC = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG", "image/webp": b"RIFF"}


class PhotoIn(BaseModel):
    kind: str
    data_url: str = Field(min_length=20, max_length=MAX_BYTES * 4 // 3 + 100)


@router.post("/photos", status_code=201)
def upload_photo(body: PhotoIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    if body.kind not in KINDS:
        bad(422, f"kind must be one of {', '.join(sorted(KINDS))}")
    m = _DATA_URL.match(body.data_url)
    if not m:
        bad(422, "Upload a JPEG, PNG or WebP image")
    try:
        data = base64.b64decode(m.group(2), validate=True)
    except (binascii.Error, ValueError):
        bad(422, "The image data is not valid base64")
    if len(data) > MAX_BYTES:
        bad(413, "Image larger than 2 MB; the PDA compresses photos automatically")
    if not data.startswith(_MAGIC[m.group(1)]):
        bad(422, "The file content does not match its image type")
    row = Photo(tenant_id=user.tenant_id, kind=body.kind, content_type=m.group(1), size_bytes=len(data), data=data,
                created_by=user.id)
    db.add(row)
    db.commit()
    return {"id": row.id, "kind": row.kind, "size_bytes": row.size_bytes}


def attach_photos(db: Session, user: User, photo_ids: list[str], *, ref_type: str, ref_id: str, client_code: str,
                  required_kinds: tuple[str, ...] = ()) -> list[Photo]:
    """Bind uploaded photos to a record; each required kind must be among them."""
    rows = []
    for pid in dict.fromkeys(photo_ids):
        row = db.scalar(select(Photo).where(Photo.id == pid, Photo.tenant_id == user.tenant_id))
        if row is None:
            bad(404, f"Photo {pid} not found; upload it again")
        if row.ref_id and (row.ref_type, row.ref_id) != (ref_type, ref_id):
            bad(409, "This photo already belongs to another record; take a new photo")
        rows.append(row)
    kinds = {r.kind for r in rows}
    missing = [k for k in required_kinds if k not in kinds]
    if missing:
        names = {"gate_in": "收柜照（开门/柜内）", "empty": "空柜照", "plate": "车牌照", "dock": "垛口照", "full": "柜满照",
                 "unplanned": "来货照片", "seal": "封条照"}
        bad(422, "Photo required: " + "、".join(names.get(k, k) for k in missing))
    for r in rows:
        r.ref_type, r.ref_id, r.client_code = ref_type, ref_id, client_code
    return rows


def photo_list(db: Session, ref_type: str, ref_id: str) -> list[dict]:
    rows = db.scalars(select(Photo).where(Photo.ref_type == ref_type, Photo.ref_id == ref_id).order_by(Photo.created_at)).all()
    return [as_dict(r, "id", "kind", "size_bytes", "created_at") for r in rows]


@router.get("/photos/{photo_id}")
def get_photo(photo_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    row = db.scalar(select(Photo).where(Photo.id == photo_id, Photo.tenant_id == user.tenant_id))
    if row is None or (user.role == "client" and row.client_code != user.client_code):
        bad(404, "Photo not found")
    return Response(row.data, media_type=row.content_type, headers={"Cache-Control": "private, max-age=86400"})
