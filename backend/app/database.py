"""
MemeGPT database layer — SQLAlchemy ORM models, session management, and query helpers.

Production features:
- SQLite WAL mode for concurrent read/write throughput
- Connection pooling with pre-ping and recycle policies
- Bulk-insert capability for seed/migration scripts
- Input sanitization with null-byte kill, Unicode normalisation, and length caps
- Composite indexes on hot query paths
- Unique constraints to prevent duplicate votes/favourites
- Complete upgraded schema (12+ columns per Gap Analysis)
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Generator, Sequence, Any, Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Session, relationship, sessionmaker
from sqlalchemy.ext.hybrid import hybrid_property

from app.config import DATABASE_URL, DB_PATH

logger = logging.getLogger("memegpt.database")

# ── SQLite PRAGMA optimizations applied on every new connection ────

SQLITE_PRAGMAS: list[str] = [
    # busy_timeout first: every later statement inherits the wait, including
    # journal_mode, which itself needs a brief exclusive lock.
    "PRAGMA busy_timeout=5000;",
    "PRAGMA journal_mode=WAL;",
    "PRAGMA synchronous=NORMAL;",
    "PRAGMA cache_size=-16000;",
    "PRAGMA mmap_size=536870912;",
    "PRAGMA temp_store=MEMORY;",
    "PRAGMA threads=4;",
]

# ── Engine ───────────────────────────────────────────────────────────

is_sqlite = DATABASE_URL.startswith("sqlite")
connect_args = {"check_same_thread": False} if is_sqlite else {}

_engine_kwargs: dict[str, Any] = {
    "connect_args": connect_args,
    "echo": False,
}

if is_sqlite:
    # SQLite does not support connection pooling parameters; use the default
    # StaticPool/NullPool that SQLAlchemy picks when pool_size is omitted.
    _engine_kwargs["pool_pre_ping"] = True
else:
    _engine_kwargs.update({
        "pool_size": 5,
        "max_overflow": 10,
        "pool_timeout": 30,
        "pool_pre_ping": True,
        "pool_recycle": 1800,
    })

engine = create_engine(DATABASE_URL, **_engine_kwargs)


@event.listens_for(engine, "connect")
def _set_connection_pragmas(dbapi_connection, _connection_record):
    """For each new WAL connection, apply performance PRAGMAs (SQLite only).

    These are best-effort: when another connection already holds the write lock
    (a long transaction, a second worker, WAL recovery) the statement raises
    ``database is locked`` and would otherwise fail the whole connect — turning a
    transient contention into an application crash. The connection is perfectly
    usable with the previous settings, so each statement is attempted
    independently and failures are logged at debug level.
    """
    if not is_sqlite:
        return

    cursor = dbapi_connection.cursor()
    try:
        for pragma in SQLITE_PRAGMAS:
            try:
                cursor.execute(pragma)
            except Exception:  # pragma: no cover - driver-specific error type
                logger.debug("SQLite pragma failed (non-fatal): %s", pragma)
        try:
            # ANALYZE may need a write lock; skipping it only costs query planning
            # statistics, never correctness.
            cursor.execute("PRAGMA optimize;")
        except Exception:  # pragma: no cover - driver-specific error type
            logger.debug("SQLite 'PRAGMA optimize' skipped: database is busy")
    finally:
        cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


# ── Declarative base ─────────────────────────────────────────────────

class Base(DeclarativeBase):
    pass


def utc_now() -> datetime:
    """Return a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


# ── Sanitization ─────────────────────────────────────────────────────

MAX_TEXT_LENGTH = 2000
MAX_NAME_LENGTH = 200

_VALID_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_WS_COLLAPSE = re.compile(r"\s+")
_SAFE_CHARS = re.compile(r"[^a-zA-Z0-9\s.,!?'\"@#&%$:;=_+()[\]{}<>/~`/|*°€₹¥^\\-]")
_HTML_TAGS = re.compile(r"<[^>]+>")


def sanitize_input(value: str, *, max_len: int = MAX_TEXT_LENGTH) -> str:
    """Sanitize a user-supplied string — remove HTML tags, null bytes, normalize whitespace, truncate."""
    if not isinstance(value, str) or not value:
        return ""
    if "\x00" in value:
        value = value.replace("\x00", "")
    value = _HTML_TAGS.sub("", value)
    value = value.encode("utf-8", errors="replace").decode("utf-8")
    value = _WS_COLLAPSE.sub(" ", value)
    value = _SAFE_CHARS.sub("", value)
    value = value[:max_len].strip()
    return value


def is_valid_input(value: str, max_len: int = MAX_TEXT_LENGTH) -> bool:
    """Return True if value passes all sanitization constraints."""
    if not isinstance(value, str):
        return False
    if len(value) == 0 or len(value) > max_len:
        return False
    if "\x00" in value:
        return False
    sanitized = sanitize_input(value, max_len=max_len)
    return sanitized == value


def is_valid_meme_id(meme_id: str) -> bool:
    """Validate UUID or standard meme ID format."""
    if not isinstance(meme_id, str) or not meme_id:
        return False
    return bool(_VALID_UUID.fullmatch(meme_id) or re.match(r"^[a-zA-Z0-9_\-\.]{1,64}$", meme_id))


# ── ORM Models ────────────────────────────────────────────────────────


def _generate_slug(context):
    params = context.get_current_parameters()
    name = params.get("name", "")
    slug_val = re.sub(r"[^a-z0-9\s-]", "", str(name).lower()).strip().replace(" ", "-")
    return slug_val[:180] or str(uuid.uuid4())[:8]


class Meme(Base):
    """
    Meme metadata table — matches Schema.md specification.
    Media files stored in Cloudflare R2, URLs stored here.
    Embeddings stored in Qdrant.
    """
    __tablename__ = "memes"

    # Primary key — matches Qdrant payload meme_id
    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))

    # Core identity
    name = Column(String(200), nullable=False, index=True)
    slug = Column(String(200), unique=True, nullable=True, default=_generate_slug, index=True)

    # Classification — stored as JSON string/object
    categories = Column(JSON, default=list)
    emotions = Column(JSON, default=list)

    # Textual content
    dialogue = Column(Text, default="")
    explanation = Column(Text, default="")
    keywords = Column(JSON, default=list)

    # Media URLs — CDN links to Cloudflare R2
    image_url = Column(String(500), nullable=True)
    gif_url = Column(String(500), nullable=True)
    mp4_url = Column(String(500), nullable=True)
    thumb_url = Column(String(500), nullable=True)
    webp_url = Column(String(500), nullable=True)

    # Legacy refs (kept for backward compatibility)
    image_ref = Column(String(500), nullable=True)
    gif_ref = Column(String(500), nullable=True)
    video_ref = Column(String(500), nullable=True)

    # Provenance
    source = Column(String(50), default="manual", index=True)
    source_id = Column(String(100), nullable=True)
    license = Column(String(50), default="fair_use", nullable=True)

    # Content flags
    nsfw = Column(Boolean, default=False, index=True)

    # Accessibility
    alt_text = Column(Text, nullable=True)

    # Moderation
    flag_count = Column(Integer, default=0)
    moderation_status = Column(String(20), default="approved")  # 'approved' | 'pending_review' | 'removed'

    # Analytics
    view_count = Column(Integer, default=0)
    download_count = Column(Integer, default=0)
    usage_count = Column(Integer, default=0)
    upvotes = Column(Integer, default=0)
    downvotes = Column(Integer, default=0)

    # Scores
    viral_score = Column(Float, default=0.0)
    popularity_score = Column(Float, default=0.0, index=True)

    # Timestamps
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)
    indexed_at = Column(DateTime, nullable=True)

    # Relationships
    votes = relationship("MemeVote", back_populates="meme", cascade="all, delete-orphan")
    usage_logs = relationship("MemeUsage", back_populates="meme", cascade="all, delete-orphan")
    favourites = relationship("FavouriteMeme", back_populates="meme", cascade="all, delete-orphan")
    feedback_entries = relationship("Feedback", back_populates="meme", cascade="all, delete-orphan")
    saved_memes = relationship("SavedMeme", back_populates="meme", cascade="all, delete-orphan")
    flags = relationship("MemeFlag", back_populates="meme", cascade="all, delete-orphan")

    __table_args__ = (
        Index("idx_memes_slug", "slug"),
        Index("idx_memes_nsfw", "nsfw"),
        Index("idx_memes_popularity", "popularity_score"),
        Index("idx_memes_source", "source"),
    )

    def __init__(self, **kwargs):
        if "slug" not in kwargs or not kwargs["slug"]:
            name = kwargs.get("name", "")
            slug_val = re.sub(r"[^a-z0-9\s-]", "", str(name).lower()).strip().replace(" ", "-")
            kwargs["slug"] = slug_val[:180] or str(uuid.uuid4())[:8]
        if "category" in kwargs and "categories" not in kwargs:
            cat = kwargs.pop("category")
            kwargs["categories"] = [cat] if cat else []
        elif "category" in kwargs:
            kwargs.pop("category")
        if "emotion" in kwargs and "emotions" not in kwargs:
            em = kwargs.pop("emotion")
            kwargs["emotions"] = [em] if em else []
        elif "emotion" in kwargs:
            kwargs.pop("emotion")
        if "is_nsfw" in kwargs and "nsfw" not in kwargs:
            kwargs["nsfw"] = kwargs.pop("is_nsfw")
        elif "is_nsfw" in kwargs:
            kwargs.pop("is_nsfw")
        col_names = self.__table__.columns.keys()
        kwargs = {k: v for k, v in kwargs.items() if k in col_names}
        super().__init__(**kwargs)

    def keywords_list(self) -> list[str]:
        if isinstance(self.keywords, list):
            return self.keywords
        if isinstance(self.keywords, str):
            try:
                return json.loads(self.keywords or "[]")
            except Exception:
                return [self.keywords]
        return []

    def categories_list(self) -> list[str]:
        if isinstance(self.categories, list):
            return self.categories
        if isinstance(self.categories, str):
            try:
                parsed = json.loads(self.categories)
                if isinstance(parsed, list):
                    return parsed
                return [self.categories]
            except Exception:
                return [self.categories]
        return ["general"]

    def emotions_list(self) -> list[str]:
        if isinstance(self.emotions, list):
            return self.emotions
        if isinstance(self.emotions, str):
            try:
                parsed = json.loads(self.emotions)
                if isinstance(parsed, list):
                    return parsed
                return [self.emotions]
            except Exception:
                return [self.emotions]
        return []

    @hybrid_property
    def category(self) -> str:
        cats = self.categories_list()
        return cats[0] if cats else "general"

    @category.setter
    def category(self, val: str) -> None:
        if isinstance(val, str):
            self.categories = [val]
        elif isinstance(val, list):
            self.categories = val

    @category.expression
    def category(cls):
        return cls.categories

    @hybrid_property
    def emotion(self) -> str:
        emots = self.emotions_list()
        return emots[0] if emots else "neutral"

    @emotion.setter
    def emotion(self, val: str) -> None:
        if isinstance(val, str):
            self.emotions = [val]
        elif isinstance(val, list):
            self.emotions = val

    @emotion.expression
    def emotion(cls):
        return cls.emotions

    @hybrid_property
    def format(self) -> str:
        if self.gif_url or self.gif_ref:
            return "gif"
        elif self.mp4_url or self.video_ref:
            return "video"
        elif self.webp_url:
            return "webp"
        return "image"

    @format.setter
    def format(self, val: str) -> None:
        pass

    @hybrid_property
    def is_nsfw(self) -> bool:
        return bool(self.nsfw)

    @is_nsfw.setter
    def is_nsfw(self, val: bool) -> None:
        self.nsfw = bool(val)

    @is_nsfw.expression
    def is_nsfw(cls):
        return cls.nsfw


    def to_dict(self) -> dict:
        """Serialize meme to API response format."""
        cats = self.categories_list()
        emots = self.emotions_list()
        kws = self.keywords_list()
        img = self.image_url or self.image_ref
        gif = self.gif_url or self.gif_ref
        mp4 = self.mp4_url or self.video_ref

        return {
            "id": self.id,
            "name": self.name,
            "slug": self.slug or re.sub(r"[^a-z0-9\s-]", "", self.name.lower()).strip().replace(" ", "-"),
            "category": cats[0] if cats else "general",
            "categories": cats,
            "emotions": emots,
            "dialogue": self.dialogue or "",
            "explanation": self.explanation or "",
            "keywords": kws,
            "image_url": img,
            "gif_url": gif,
            "mp4_url": mp4,
            "thumb_url": self.thumb_url,
            "webp_url": self.webp_url,
            # Legacy fields (keep for frontend compatibility)
            "imageRef": img,
            "gifRef": gif,
            "videoRef": mp4,
            "thumbUrl": self.thumb_url,
            "formats": {
                "image": img,
                "gif": gif,
                "mp4": mp4,
                "webp": self.webp_url,
                "thumb": self.thumb_url,
            },
            "source": self.source or "manual",
            "source_id": self.source_id,
            "license": self.license or "fair_use",
            "nsfw": bool(self.nsfw),
            "alt_text": self.alt_text or f"Meme: {self.name}",
            "flag_count": self.flag_count or 0,
            "moderation_status": self.moderation_status or "approved",
            "view_count": self.view_count or 0,
            "download_count": self.download_count or 0,
            "usage_count": self.usage_count or 0,
            "usageCount": self.usage_count or 0,
            "upvotes": self.upvotes or 0,
            "downvotes": self.downvotes or 0,
            "viral_score": round(self.viral_score or 0.0, 2),
            "viralScore": round(self.viral_score or 0.0, 2),
            "popularity_score": round(self.popularity_score or 0.0, 2),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "indexed_at": self.indexed_at.isoformat() if self.indexed_at else None,
        }


class MemeUsage(Base):
    __tablename__ = "meme_usage"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    meme_id = Column(String(64), ForeignKey("memes.id", ondelete="CASCADE"), nullable=False, index=True)
    query = Column(Text, nullable=False)
    session_id = Column(String(64), nullable=False, index=True)
    confidence = Column(Float, nullable=True)
    used_at = Column(DateTime, default=utc_now)
    meme = relationship("Meme", back_populates="usage_logs")


class MemeVote(Base):
    __tablename__ = "meme_votes"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    meme_id = Column(String(64), ForeignKey("memes.id", ondelete="CASCADE"), nullable=False, index=True)
    session_id = Column(String(64), nullable=False, index=True)
    vote = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=utc_now)

    __table_args__ = (
        UniqueConstraint("meme_id", "session_id", name="uq_meme_session_vote"),
    )
    meme = relationship("Meme", back_populates="votes")


class FavouriteMeme(Base):
    __tablename__ = "favourite_memes"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    meme_id = Column(String(64), ForeignKey("memes.id", ondelete="CASCADE"), nullable=False)
    session_id = Column(String(64), nullable=False, index=True)
    created_at = Column(DateTime, default=utc_now)

    __table_args__ = (
        UniqueConstraint("meme_id", "session_id", name="uq_meme_session_fav"),
    )
    meme = relationship("Meme", back_populates="favourites")


FavoriteMeme = FavouriteMeme


class MemeFlag(Base):
    """Community flagging — users report inappropriate memes."""
    __tablename__ = "meme_flags"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    meme_id = Column(String(64), ForeignKey("memes.id", ondelete="CASCADE"), nullable=False, index=True)
    reporter_ip = Column(String(45), nullable=True)
    reporter_user_id = Column(String(64), nullable=True)
    reason = Column(String(50), nullable=False)  # 'nsfw' | 'offensive' | 'copyright' | 'spam' | 'other'
    details = Column(Text, default="")
    status = Column(String(20), default="pending")  # 'pending' | 'reviewed' | 'removed' | 'dismissed'
    reviewed_by = Column(String(64), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utc_now)

    meme = relationship("Meme", back_populates="flags")

    __table_args__ = (
        Index("idx_flags_meme_status", "meme_id", "status"),
    )


class DMCANotice(Base):
    """DMCA copyright notices and takedown requests (MOD-07)."""
    __tablename__ = "dmca_notices"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    meme_id = Column(String(64), ForeignKey("memes.id", ondelete="SET NULL"), nullable=True, index=True)
    claimant_name = Column(String(200), nullable=False)
    claimant_email = Column(String(255), nullable=False)
    copyrighted_work = Column(Text, nullable=False)
    infringing_url = Column(String(500), nullable=False)
    action_taken = Column(String(50), default="takedown")
    status = Column(String(20), default="processed")
    notes = Column(Text, default="")
    created_at = Column(DateTime, default=utc_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "meme_id": self.meme_id,
            "claimant_name": self.claimant_name,
            "claimant_email": self.claimant_email,
            "copyrighted_work": self.copyrighted_work,
            "infringing_url": self.infringing_url,
            "action_taken": self.action_taken,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class AdminAuditLog(Base):
    """Audit log capturing all administrative mutations and security actions (ADM-03)."""
    __tablename__ = "admin_audit_logs"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    actor_id = Column(String(64), nullable=True, index=True)
    action = Column(String(50), nullable=False, index=True)
    target_type = Column(String(50), nullable=False)
    target_id = Column(String(64), nullable=True)
    details = Column(JSON, default=dict)
    created_at = Column(DateTime, default=utc_now, index=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "actor_id": self.actor_id,
            "action": self.action,
            "target_type": self.target_type,
            "target_id": self.target_id,
            "details": self.details or {},
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class User(Base):
    """
    User accounts — supports OAuth, credentials, plan tiers, and preferences.
    """
    __tablename__ = "users"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    email = Column(String(255), unique=True, nullable=True, index=True)
    name = Column(String(200), nullable=True)
    username = Column(String(100), nullable=True)
    avatar_url = Column(String(500), nullable=True)
    hashed_password = Column(String(255), nullable=True)

    # OAuth
    oauth_provider = Column(String(50), nullable=True)  # 'google' | 'github' | None
    oauth_id = Column(String(255), nullable=True)

    # Plan & preferences
    plan = Column(String(20), default="free")
    preferences = Column(JSON, default=dict)
    rate_limit = Column(Integer, default=120)

    # Preference shortcuts
    preferred_format = Column(String(20), default="gif")
    theme = Column(String(20), default="dark")
    nsfw_enabled = Column(Boolean, default=False)
    favourite_categories = Column(JSON, default=list)

    is_active = Column(Boolean, default=True)
    is_admin = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utc_now)
    last_login = Column(DateTime, nullable=True)

    saved_memes = relationship("SavedMeme", back_populates="user", cascade="all, delete-orphan")
    feedback_entries = relationship("Feedback", back_populates="user")
    api_keys = relationship("ApiKey", back_populates="user", cascade="all, delete-orphan")
    device_tokens = relationship("DeviceToken", back_populates="user")

    __table_args__ = (
        Index("idx_users_email", "email"),
        Index("idx_users_oauth", "oauth_provider", "oauth_id"),
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "email": self.email,
            "name": self.name,
            "username": self.username or self.name,
            "avatar_url": self.avatar_url,
            "plan": self.plan,
            "preferences": self.preferences or {},
            "preferred_format": self.preferred_format or "gif",
            "theme": self.theme or "dark",
            "nsfw_enabled": bool(self.nsfw_enabled),
            "favourite_categories": self.favourite_categories or [],
            "oauth_provider": self.oauth_provider,
            "is_active": self.is_active,
            "is_admin": self.is_admin,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class SavedMeme(Base):
    __tablename__ = "saved_memes"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    meme_id = Column(String(64), ForeignKey("memes.id", ondelete="CASCADE"), nullable=False, index=True)
    collection_name = Column(String(100), default="Favorites", nullable=False)
    created_at = Column(DateTime, default=utc_now)

    user = relationship("User", back_populates="saved_memes")
    meme = relationship("Meme", back_populates="saved_memes")


class Feedback(Base):
    __tablename__ = "feedback"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(String(64), nullable=True, default="anonymous", index=True)
    user_id = Column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    meme_id = Column(String(64), ForeignKey("memes.id", ondelete="CASCADE"), nullable=False, index=True)
    query_text = Column(Text, nullable=True)
    query_id = Column(String(64), nullable=True)
    action = Column(String(50), nullable=False, index=True)
    format = Column(String(20), nullable=True, default="image")
    created_at = Column(DateTime, default=utc_now, index=True)

    user = relationship("User", back_populates="feedback_entries")
    meme = relationship("Meme", back_populates="feedback_entries")


class SearchLog(Base):
    """
    Anonymized search analytics — NO PII stored.
    Matches Schema.md specification (GDPR compliant).
    """
    __tablename__ = "search_logs"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    query_hash = Column(String(32), nullable=True, index=True)
    session_id = Column(String(64), nullable=True, index=True)
    result_count = Column(Integer, default=0)
    top_meme_id = Column(String(64), nullable=True)
    latency_ms = Column(Float, default=0.0)
    cache_hit = Column(Boolean, default=False)
    model_used = Column(String(50), nullable=True)
    emotion_detected = Column(String(50), nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)

    __table_args__ = (
        Index("idx_search_logs_created_at", "created_at"),
        Index("idx_search_logs_query_hash", "query_hash"),
    )

    def __init__(self, **kwargs):
        if "query" in kwargs and "query_hash" not in kwargs:
            raw_query = kwargs.pop("query")
            if raw_query:
                import hashlib
                kwargs["query_hash"] = hashlib.md5(str(raw_query).strip().lower().encode("utf-8")).hexdigest()
            else:
                kwargs["query_hash"] = None
        elif "query" in kwargs:
            kwargs.pop("query")

        if "match_count" in kwargs and "result_count" not in kwargs:
            kwargs["result_count"] = kwargs.pop("match_count")
        elif "match_count" in kwargs:
            kwargs.pop("match_count")

        super().__init__(**kwargs)

    @property
    def match_count(self) -> int:
        return self.result_count or 0

    @match_count.setter
    def match_count(self, val: int):
        self.result_count = val

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "query_hash": self.query_hash,
            "session_id": self.session_id,
            "result_count": self.result_count,
            "match_count": self.result_count,
            "top_meme_id": self.top_meme_id,
            "latency_ms": self.latency_ms,
            "cache_hit": self.cache_hit,
            "model_used": self.model_used,
            "emotion_detected": self.emotion_detected,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }



class ApiKey(Base):
    __tablename__ = "api_keys"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String(100), default="Default API Key")
    key_hash = Column(String(64), unique=True, nullable=False, index=True)
    prefix = Column(String(32), nullable=False)
    tier = Column(String(20), default="free")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    revoked = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utc_now)
    last_used = Column(DateTime, nullable=True)
    rate_limit = Column(Integer, nullable=True)

    user = relationship("User", back_populates="api_keys")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "prefix": self.prefix,
            "tier": self.tier,
            "rate_limit": self.rate_limit or 120,
            "revoked": self.revoked,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class DeviceToken(Base):
    """Push notification tokens registered by the mobile client.

    The mobile app obtains an Expo push token (APNs on iOS, FCM on Android) after
    the user grants notification permission. Until this table existed there was
    nowhere to send it, so the client hook was dead code and "push
    notifications" was a documented feature with no implementation behind it.
    """
    __tablename__ = "device_tokens"

    id = Column(String(64), primary_key=True, default=lambda: str(uuid.uuid4()))
    token = Column(String(255), unique=True, nullable=False, index=True)
    platform = Column(String(20), nullable=False, default="android")  # ios | android | web
    user_id = Column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    app_version = Column(String(32), nullable=True)
    active = Column(Boolean, default=True, index=True)
    created_at = Column(DateTime, default=utc_now)
    last_seen_at = Column(DateTime, default=utc_now)

    user = relationship("User", back_populates="device_tokens")

    __table_args__ = (
        Index("idx_device_tokens_platform_active", "platform", "active"),
    )

    def to_dict(self) -> dict:
        # Never echo the full token back: it is a device credential.
        preview = (self.token or "")[:14]
        return {
            "id": self.id,
            "token_preview": f"{preview}…" if self.token else "",
            "platform": self.platform,
            "user_id": self.user_id,
            "app_version": self.app_version,
            "active": bool(self.active),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
        }


# ── Session factory utilities ──────────────────────────────────────


def get_db() -> Generator[Session, None, None]:
    """Yield a Session for FastAPI Depends dependency injection."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db(drop_all: bool = False) -> None:
    """Create all tables (optionally removing previous) and ensure missing columns are added."""
    if drop_all:
        Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    if is_sqlite:
        with engine.connect() as conn:
            # Check memes columns
            cursor = conn.exec_driver_sql("PRAGMA table_info(memes)")
            existing_meme_cols = {row[1] for row in cursor.fetchall()}
            if "alt_text" not in existing_meme_cols:
                conn.exec_driver_sql("ALTER TABLE memes ADD COLUMN alt_text TEXT")
            if "flag_count" not in existing_meme_cols:
                conn.exec_driver_sql("ALTER TABLE memes ADD COLUMN flag_count INTEGER DEFAULT 0")
            if "moderation_status" not in existing_meme_cols:
                conn.exec_driver_sql("ALTER TABLE memes ADD COLUMN moderation_status VARCHAR(20) DEFAULT 'approved'")

            # Check users columns
            cursor = conn.exec_driver_sql("PRAGMA table_info(users)")
            existing_user_cols = {row[1] for row in cursor.fetchall()}
            if "oauth_provider" not in existing_user_cols:
                conn.exec_driver_sql("ALTER TABLE users ADD COLUMN oauth_provider VARCHAR(50)")
            if "oauth_id" not in existing_user_cols:
                conn.exec_driver_sql("ALTER TABLE users ADD COLUMN oauth_id VARCHAR(255)")
            if "rate_limit" not in existing_user_cols:
                conn.exec_driver_sql("ALTER TABLE users ADD COLUMN rate_limit INTEGER DEFAULT 120")
            if "username" not in existing_user_cols:
                conn.exec_driver_sql("ALTER TABLE users ADD COLUMN username VARCHAR(100)")
            if "preferred_format" not in existing_user_cols:
                conn.exec_driver_sql("ALTER TABLE users ADD COLUMN preferred_format VARCHAR(20) DEFAULT 'gif'")
            if "theme" not in existing_user_cols:
                conn.exec_driver_sql("ALTER TABLE users ADD COLUMN theme VARCHAR(20) DEFAULT 'dark'")
            if "nsfw_enabled" not in existing_user_cols:
                conn.exec_driver_sql("ALTER TABLE users ADD COLUMN nsfw_enabled BOOLEAN DEFAULT 0")
            if "favourite_categories" not in existing_user_cols:
                conn.exec_driver_sql("ALTER TABLE users ADD COLUMN favourite_categories JSON DEFAULT '[]'")
            conn.commit()


def bulk_insert_memes(items: Sequence[dict]) -> int:
    """Efficiently insert many meme records."""
    db = SessionLocal()
    try:
        objs = []
        for item in items:
            valid_keys = Meme.__table__.columns.keys()
            filtered = {k: v for k, v in item.items() if k in valid_keys}
            objs.append(Meme(**filtered))
        db.add_all(objs)
        db.commit()
        return len(objs)
    finally:
        db.close()