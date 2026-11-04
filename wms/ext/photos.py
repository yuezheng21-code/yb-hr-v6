"""Evidence photos (收柜照 / 空柜照 / 车牌照 / 垛口照 / 柜满照 / 破损照).

The PDA compresses the camera picture in the browser and posts it as a data URL; the image is
kept in the database (bytea) so evidence survives redeploys without extra infrastructure.
Photos are uploaded first and attached when the step that requires them is confirmed, so a
step can check server-side that its evidence exists and belongs to it.
"""
from __future__ import annotations

import base64
import binascii
import json
import re

import hashlib
import hmac
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from main import User, current_user, db_session, require_roles
from ext.common import as_dict, bad
from ext.models import Client, MediaChunk, Photo

router = APIRouter(prefix="/api/v2", tags=["wms photos"])

MAX_BYTES = 2_000_000
KINDS = {"gate_in", "door_closed", "doors_open", "seal", "empty", "plate", "dock", "full", "damage", "unplanned", "other"}
VIDEO_KINDS = {"unload_video"}
LABELS = {"door_closed": "带柜号的闭门照", "doors_open": "双开门照", "seal": "铅封照", "gate_in": "收柜照", "empty": "空柜照",
          "plate": "车牌照", "dock": "垛口照", "full": "柜满照", "unplanned": "来货照片（含面单/唛头）", "unload_video": "开柜全过程视频"}
# 退货与维修的证据（专项方案 3.2 / W4）：每一步必拍哪些由等级标准定（ext/grading.py），服务端检查（ext/return_units.py）
RETURN_KINDS = {"outer_box": "外箱照（含面单）", "shipping_label": "面单照", "parcel_seal": "封口 / 胶带照",
                "contents": "开箱内容照（含配件）", "serial_plate": "序列号 / IMEI 铭牌照", "defect": "缺陷照",
                "test_record": "测试记录（截图或文件照片）", "after_repair": "维修后照片", "packed": "包装完成照（含标签）",
                "destruction": "销毁 / 回收前照片", "handover": "交接单 / 证书照", "battery": "电池状况照"}
RETURN_VIDEO_KINDS = {"unbox_video": "开箱全过程视频"}
KINDS |= set(RETURN_KINDS)
VIDEO_KINDS |= set(RETURN_VIDEO_KINDS)
LABELS.update(RETURN_KINDS)
LABELS.update(RETURN_VIDEO_KINDS)
# A container at the door: number visible with doors shut, both doors open, the seal. Clients who ask
# for it also get the whole opening on video (client setting 开柜需录像).
CONTAINER_IN = ("door_closed", "doors_open", "seal")
MAX_VIDEO_BYTES = 500_000_000
CHUNK_BYTES = 4_000_000


def container_in_kinds(db: Session, tenant_id: str, client_code: str) -> tuple[str, ...]:
    client = db.scalar(select(Client).where(Client.tenant_id == tenant_id, Client.code == client_code)) if client_code else None
    return CONTAINER_IN + (("unload_video",) if client and client.require_unload_video else ())


@router.get("/photo-requirements")
def photo_requirements(step: str, client_code: str = "", user: User = Depends(require_roles("admin", "worker")),
                       db: Session = Depends(db_session)):
    """What a step needs, so the PDA asks exactly what the server will check: [{kind, label, video}]."""
    kinds = {"container_in": container_in_kinds(db, user.tenant_id, client_code)}.get(step)
    if kinds is None:
        bad(404, "Unknown step")
    return [{"kind": k, "label": LABELS[k], "video": k in VIDEO_KINDS} for k in kinds]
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
        if row.status != "ready":
            bad(409, "The video has not finished uploading; wait for ✓ or record again")
        rows.append(row)
    kinds = {r.kind for r in rows}
    missing = [k for k in required_kinds if k not in kinds]
    if missing:
        bad(422, "缺少：" + "、".join(LABELS.get(k, k) for k in missing))
    for r in rows:
        r.ref_type, r.ref_id, r.client_code = ref_type, ref_id, client_code
    return rows


def photo_list(db: Session, ref_type: str, ref_id: str) -> list[dict]:
    rows = db.scalars(select(Photo).where(Photo.ref_type == ref_type, Photo.ref_id == ref_id).order_by(Photo.created_at)).all()
    return [{**as_dict(r, "id", "kind", "size_bytes", "created_at"), "video": r.content_type.startswith("video/")} for r in rows]


# Label photos show the end customer's name and address (外箱照含面单 / 面单照): data minimisation (Art. 5 (1) c DSGVO) — the
# client portal never gets them unless the client's own grade standard explicitly sets client_label_photos: true (the default
# standard never does). Retention: docs/逆向处理默认标准.md (照片 / 个人数据).
LABEL_PHOTO_KINDS = ("outer_box", "shipping_label")
LABEL_PHOTO_REFUSED = ("外箱照 / 面单照上有终端客户的姓名和地址：客户账号默认看不到（数据最少原则）。需要核对面单时请联系仓库；"
                       "要长期开放，须在贵方的等级标准里明确约定（client_label_photos）")


def client_may_see_kind(db: Session, tenant_id: str, client_code: str, kind: str) -> bool:
    """Client accounts see every evidence kind except the label photos, unless a current grade standard of that client
    (any work package) explicitly enables them (client_label_photos: true)."""
    if kind not in LABEL_PHOTO_KINDS:
        return True
    if not client_code:
        return False
    from ext.models import GradeStandard
    for raw in db.scalars(select(GradeStandard.content_json).where(GradeStandard.tenant_id == tenant_id, GradeStandard.client_code == client_code,
                                                                   GradeStandard.current.is_(True))).all():
        try:
            if json.loads(raw or "{}").get("client_label_photos") is True:
                return True
        except (TypeError, ValueError, AttributeError):
            continue
    return False


@router.get("/photos/{photo_id}")
def get_photo(photo_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    row = db.scalar(select(Photo).where(Photo.id == photo_id, Photo.tenant_id == user.tenant_id))
    if row is None or (user.role == "client" and row.client_code != user.client_code):
        bad(404, "Photo not found")
    if user.role == "client" and not client_may_see_kind(db, user.tenant_id, row.client_code, row.kind):
        bad(403, LABEL_PHOTO_REFUSED)
    return Response(row.data, media_type=row.content_type, headers={"Cache-Control": "private, max-age=86400"})


# ── videos (开柜全过程) ─────────────────────────────────────────────────────────

class VideoIn(BaseModel):
    kind: str
    size_bytes: int = Field(gt=0, le=MAX_VIDEO_BYTES)
    content_type: str = Field(pattern=r"^video/[a-z0-9.+-]+$")


@router.post("/videos", status_code=201)
def start_video(body: VideoIn, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    """Announce a video; then PUT its pieces (≤ 4 MB each, in order) and POST finish."""
    if body.kind not in VIDEO_KINDS:
        bad(422, "Unknown video kind")
    row = Photo(tenant_id=user.tenant_id, kind=body.kind, content_type=body.content_type, size_bytes=body.size_bytes, data=b"",
                created_by=user.id, status="uploading")
    db.add(row)
    db.commit()
    return {"id": row.id, "chunk_bytes": CHUNK_BYTES}


def _own_video(db: Session, user: User, vid: str) -> Photo:
    row = db.scalar(select(Photo).where(Photo.id == vid, Photo.tenant_id == user.tenant_id))
    if row is None or not row.content_type.startswith("video/"):
        bad(404, "Video not found")
    return row


@router.put("/videos/{vid}/chunks/{seq}")
async def put_chunk(vid: str, seq: int, request: Request, user: User = Depends(require_roles("admin", "worker")),
                    db: Session = Depends(db_session)):
    row = _own_video(db, user, vid)
    if row.status != "uploading":
        bad(409, "The video is already complete")
    data = await request.body()
    if not data or len(data) > CHUNK_BYTES or seq < 0 or seq * CHUNK_BYTES >= row.size_bytes:
        bad(422, "Invalid piece")
    old = db.scalar(select(MediaChunk).where(MediaChunk.photo_id == vid, MediaChunk.seq == seq))
    if old is not None:  # a retried piece replaces the first try
        db.delete(old)
    db.add(MediaChunk(photo_id=vid, seq=seq, data=data))
    db.commit()
    return {"seq": seq, "bytes": len(data)}


@router.post("/videos/{vid}/finish")
def finish_video(vid: str, user: User = Depends(require_roles("admin", "worker")), db: Session = Depends(db_session)):
    row = _own_video(db, user, vid)
    chunks = db.execute(select(MediaChunk.seq, MediaChunk.data).where(MediaChunk.photo_id == vid).order_by(MediaChunk.seq)).all()
    expected = -(-row.size_bytes // CHUNK_BYTES)
    if [c.seq for c in chunks] != list(range(expected)) or sum(len(c.data) for c in chunks) != row.size_bytes:
        bad(409, "Some pieces are missing; the upload continues automatically")
    row.status = "ready"
    db.commit()
    return {"id": row.id, "kind": row.kind, "size_bytes": row.size_bytes}


def _sig(vid: str, exp: int) -> str:
    import main
    return hmac.new(("media:" + main.JWT_SECRET).encode(), f"{vid}.{exp}".encode(), hashlib.sha256).hexdigest()[:32]


@router.get("/media/{vid}/link")
def media_link(vid: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    """A 10-minute link the video player can open without the login header."""
    row = _own_video(db, user, vid)
    if user.role == "client" and row.client_code != user.client_code:
        bad(404, "Video not found")
    exp = int(time.time()) + 600
    return {"url": f"/api/v2/media/{vid}/play?exp={exp}&sig={_sig(vid, exp)}", "content_type": row.content_type}


@router.get("/media/{vid}/play")
def media_play(vid: str, exp: int, sig: str, request: Request, db: Session = Depends(db_session)):
    """Streams the video, with byte ranges (players seek; iPhone Safari needs them)."""
    if exp < time.time() or not hmac.compare_digest(sig, _sig(vid, exp)):
        bad(403, "Link expired; open the video again")
    row = db.scalar(select(Photo).where(Photo.id == vid, Photo.status == "ready"))
    if row is None or not row.content_type.startswith("video/"):
        bad(404, "Video not found")
    size, start, end, status = row.size_bytes, 0, row.size_bytes - 1, 200
    m = re.match(r"bytes=(\d*)-(\d*)$", request.headers.get("range", ""))
    if m and (m.group(1) or m.group(2)):
        if m.group(1):
            start, end = int(m.group(1)), min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
        else:
            start, end = max(0, size - int(m.group(2))), size - 1
        if start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        status = 206

    def stream():
        from main import SessionLocal
        with SessionLocal() as s:
            for seq in range(start // CHUNK_BYTES, end // CHUNK_BYTES + 1):
                data = s.scalar(select(MediaChunk.data).where(MediaChunk.photo_id == vid, MediaChunk.seq == seq))
                lo = max(start - seq * CHUNK_BYTES, 0)
                hi = min(end - seq * CHUNK_BYTES, len(data) - 1)
                yield data[lo:hi + 1]

    headers = {"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1), "Cache-Control": "private, max-age=600"}
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(stream(), status_code=status, media_type=row.content_type, headers=headers)
