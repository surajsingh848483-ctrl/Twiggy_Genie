import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator

router = APIRouter(prefix="/api", tags=["Authentication and profile"])
DB = Path(__file__).with_name("twiggy_auth.sqlite3")
bearer = HTTPBearer(auto_error=False)
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[Text] = Field(max_length=100)
    city: Text
    budget: int = Field(ge=0, strict=True)

    @field_validator("allergens")
    @classmethod
    def normalize(cls, values):
        return sorted({value.casefold() for value in values})


class FullProfile(Profile):
    address: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")]
    password: SecretStr = Field(min_length=15, max_length=128)


class Signup(Login):
    profile: FullProfile


class Token(BaseModel):
    token: str


class User(Profile):
    id: int
    username: str | None
    address: str | None


@contextmanager
def database():
    db = sqlite3.connect(DB, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db
    finally:
        db.close()


with database() as db:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            username TEXT UNIQUE COLLATE NOCASE,
            salt BLOB,
            password_hash BLOB,
            profile TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            digest BLOB PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            expires INTEGER NOT NULL
        );
    """)


def derive(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.get_secret_value().encode(), salt, 600_000)


def digest(token):
    return hashlib.sha256(token.encode()).digest()


def issue(db, user_id):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
    db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(token), user_id, now + 86400))
    return Token(token=token)


@router.post("/auth/signup", status_code=201)
def signup(body: Signup) -> Token:
    salt = secrets.token_bytes(16)
    hashed = derive(body.password, salt)
    with database() as db:
        try:
            row = db.execute(
                "INSERT INTO users(username,salt,password_hash,profile) VALUES (?,?,?,?)",
                (body.username, salt, hashed, body.profile.model_dump_json()),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Username already taken") from None
        return issue(db, row.lastrowid)


@router.post("/auth/login")
def login(body: Login) -> Token:
    with database() as db:
        row = db.execute("SELECT * FROM users WHERE username=?", (body.username,)).fetchone()
        hashed = derive(body.password, row["salt"] if row else bytes(16))
        if not row or not secrets.compare_digest(row["password_hash"], hashed):
            raise HTTPException(401, "Invalid username or password")
        return issue(db, row["id"])


@router.post("/eval/token")
def eval_token(profile: Profile) -> Token:
    with database() as db:
        row = db.execute("INSERT INTO users(profile) VALUES (?)", (profile.model_dump_json(),))
        return issue(db, row.lastrowid)


def session_key(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if credentials is None:
        raise HTTPException(401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"})
    return digest(credentials.credentials)


def current_user(key: bytes = Depends(session_key)) -> User:
    with database() as db:
        row = db.execute(
            """SELECT u.id, u.username, u.profile FROM users u
               JOIN sessions s ON u.id=s.user_id WHERE s.digest=? AND s.expires>?""",
            (key, int(time.time())),
        ).fetchone()
    if not row:
        raise HTTPException(401, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    data = json.loads(row["profile"])
    data.setdefault("address", None)
    return User(id=row["id"], username=row["username"], **data)


@router.get("/profile")
def get_profile(user: User = Depends(current_user)) -> User:
    return user


@router.put("/profile")
def update_profile(profile: FullProfile, user: User = Depends(current_user)) -> User:
    with database() as db:
        db.execute("UPDATE users SET profile=? WHERE id=?", (profile.model_dump_json(), user.id))
    return User(id=user.id, username=user.username, **profile.model_dump())


@router.post("/auth/logout")
def logout(user: User = Depends(current_user), key: bytes = Depends(session_key)):
    with database() as db:
        db.execute("DELETE FROM sessions WHERE digest=? AND user_id=?", (key, user.id))
    return {"message": "Logged out"}
