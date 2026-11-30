"""
MemeGPT — Favorites & Collections Endpoints (FIXED & FULL SPECIFICATION).

Provides full collection management, anonymous session favorites,
recently viewed/copied limits, and storage quotas.
Specifications:
  - 08_Features/Favorites_Collections.md
  - 07_Missing_API_Routes.md
"""

import logging
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Query, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db, Meme
from app.services.favorites_service import (
    create_collection as svc_create_collection,
    list_collections as svc_list_collections,
    delete_collection as svc_delete_collection,
    save_meme_to_collection as svc_save_meme,
    remove_meme_from_collection as svc_remove_meme,
    list_saved_memes as svc_list_saved_memes,
    add_recently_viewed as svc_add_recently_viewed,
    add_recently_copied as svc_add_recently_copied,
    get_favorites_storage_limits as svc_get_storage_limits,
    _USER_STORAGE,
)

logger = logging.getLogger("memegpt.api.collections")
router = APIRouter(tags=["Favorites & Collections"])

_session_favorites: dict[str, set[str]] = {}


class ToggleFavoriteRequest(BaseModel):
    memeId: str
    sessionId: str


class CreateCollectionRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    icon: str = "folder"
    meme_ids: List[str] = Field(default_factory=list)


class SaveMemeToCollectionRequest(BaseModel):
    meme_id: str
    name: str = ""
    thumbnail_url: str = ""
    collection: str = "Favorites"


# ── Legacy & Simple Favorites Endpoints ───────────────────────────────────────

@router.get("/favorites", summary="Get saved memes for session")
def get_favorites(
    sessionId: str = Query("", description="Anonymous session ID"),
    session_id: str = Query("", description="Session ID alternative"),
    db: Session = Depends(get_db),
):
    sid = sessionId or session_id or "anonymous"
    memes = svc_list_saved_memes(user_id=sid)
    return memes


@router.post("/favorites", summary="Toggle favorite for meme")
@router.post("/favorites/toggle", summary="Toggle favorite alias")
def toggle_favorite(
    body: ToggleFavoriteRequest,
    db: Session = Depends(get_db),
):
    session_id = body.sessionId or "anonymous"
    meme_id = body.memeId

    if session_id not in _session_favorites:
        _session_favorites[session_id] = set()

    favorites = _session_favorites[session_id]
    try:
        saved_items = svc_list_saved_memes(user_id=session_id)
        saved_ids = {str(m.get("memeId") or m.get("id")) for m in saved_items}
    except Exception:
        saved_ids = set()

    is_currently_fav = meme_id in favorites or meme_id in saved_ids
    if is_currently_fav:
        favorites.discard(meme_id)
        is_favorite = False
        try:
            removed = svc_remove_meme(user_id=session_id, meme_id=meme_id, collection="Favorites")
            if not removed:
                svc_remove_meme(user_id=session_id, meme_id=meme_id)
        except Exception:
            pass
    else:
        favorites.add(meme_id)
        is_favorite = True
        meme_name = "Saved Meme"
        thumb_url = ""
        if db is not None:
            try:
                meme_obj = db.query(Meme).filter((Meme.id == meme_id) | (Meme.slug == meme_id)).first()
                if meme_obj is not None:
                    meme_name = meme_obj.name or meme_name
                    thumb_url = (
                        meme_obj.thumb_url
                        or meme_obj.image_url
                        or meme_obj.image_ref
                        or meme_obj.gif_url
                        or meme_obj.gif_ref
                        or ""
                    )
            except Exception:
                pass
        try:
            svc_save_meme(
                user_id=session_id,
                meme_id=meme_id,
                name=meme_name,
                thumbnail_url=thumb_url,
                collection="Favorites",
            )
        except Exception:
            pass

    return {"isFavorite": is_favorite, "memeId": meme_id}


# ── Extended Collections Endpoints ────────────────────────────────────────────

@router.get("/collections", summary="List collections")
def list_collections(
    session_id: str = Query("anonymous", description="Session / User ID"),
    sessionId: str = Query("", description="Alternative Session ID"),
):
    sid = sessionId or session_id or "anonymous"
    return svc_list_collections(user_id=sid)


@router.post("/collections", summary="Create custom collection")
def create_collection(
    body: CreateCollectionRequest,
    session_id: str = Query("anonymous", description="Session / User ID"),
    sessionId: str = Query("", description="Alternative Session ID"),
):
    sid = sessionId or session_id or "anonymous"
    try:
        res = svc_create_collection(user_id=sid, name=body.name, icon=body.icon)
        for m_id in body.meme_ids:
            try:
                svc_save_meme(user_id=sid, meme_id=m_id, name="Saved Meme", collection=body.name)
            except Exception:
                pass
        return res
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/collections/recent-viewed", summary="List recently viewed memes")
def get_recently_viewed(
    session_id: str = Query("anonymous", description="Session / User ID"),
    sessionId: str = Query("", description="Alternative Session ID"),
):
    sid = sessionId or session_id or "anonymous"
    store = _USER_STORAGE.get(sid, {})
    return {"recent_viewed": store.get("recent_viewed", [])}


@router.get("/collections/recent-copied", summary="List recently copied memes")
def get_recently_copied(
    session_id: str = Query("anonymous", description="Session / User ID"),
    sessionId: str = Query("", description="Alternative Session ID"),
):
    sid = sessionId or session_id or "anonymous"
    store = _USER_STORAGE.get(sid, {})
    return {"recent_copied": store.get("recent_copied", [])}


@router.get("/collections/storage-limits", summary="Get storage capacity and limits")
def get_storage_limits():
    return {"limits": svc_get_storage_limits()}


@router.post("/collections/memes", summary="Save meme to collection")
def save_meme_to_collection(
    body: SaveMemeToCollectionRequest,
    session_id: str = Query("anonymous", description="Session / User ID"),
    sessionId: str = Query("", description="Alternative Session ID"),
):
    sid = sessionId or session_id or "anonymous"
    return svc_save_meme(
        user_id=sid,
        meme_id=body.meme_id,
        name=body.name,
        thumbnail_url=body.thumbnail_url,
        collection=body.collection,
    )


@router.delete("/collections/memes/{meme_id}", summary="Remove meme from collection")
def remove_meme_from_collection(
    meme_id: str,
    session_id: str = Query("anonymous", description="Session / User ID"),
    sessionId: str = Query("", description="Alternative Session ID"),
    collection: str = Query("Favorites", description="Collection name"),
):
    sid = sessionId or session_id or "anonymous"
    return svc_remove_meme(user_id=sid, meme_id=meme_id, collection=collection)


# ── Parameterized collection routes (MUST be declared after static paths) ────

@router.get("/collections/{name}", summary="Get memes in collection")
def get_collection_by_name(
    name: str,
    session_id: str = Query("anonymous", description="Session / User ID"),
    sessionId: str = Query("", description="Alternative Session ID"),
):
    sid = sessionId or session_id or "anonymous"
    memes = svc_list_saved_memes(user_id=sid, collection=name)
    return {
        "collection_name": name,
        "item_count": len(memes),
        "items": memes,
    }


@router.delete("/collections/{name}", summary="Delete custom collection")
def delete_collection(
    name: str,
    session_id: str = Query("anonymous", description="Session / User ID"),
    sessionId: str = Query("", description="Alternative Session ID"),
):
    sid = sessionId or session_id or "anonymous"
    try:
        return svc_delete_collection(user_id=sid, name=name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/collections/{collection_name}/items/{meme_id}", summary="Remove meme from named collection")
def remove_item_from_named_collection(
    collection_name: str,
    meme_id: str,
    session_id: str = Query("anonymous", description="Session / User ID"),
    sessionId: str = Query("", description="Alternative Session ID"),
):
    sid = sessionId or session_id or "anonymous"
    return svc_remove_meme(user_id=sid, meme_id=meme_id, collection=collection_name)
