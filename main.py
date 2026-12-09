from fastapi import FastAPI
from google import genai
from fastapi.middleware.cors import CORSMiddleware

from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Field, Session, SQLModel, create_engine, select, text
from datetime import datetime, timezone
import base64
import uuid
from pathlib import Path
from fastapi.responses import FileResponse
import hashlib
import hmac
import json
import os
import secrets
import time


class Usuario(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    nombre: str
    username: str = Field(unique=True, index=True)
    password_hash: str

class Mensaje(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    rol: str
    texto: str
    fecha: str
    conversacion_id: int | None = Field(default=None, foreign_key="conversacion.id")
    usuario_id: int | None = Field(default=None, foreign_key="usuario.id", index=True)
    tipo: str = Field(default="texto")  # "texto" | "imagen"
    imagen_path: str | None = Field(default=None)

class Conversacion(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    nombre_conversacion: str
    usuario_id: int | None = Field(default=None, foreign_key="usuario.id", index=True)

sqlite_file_name = "chatbot.db"
sqlite_url = f"sqlite:///{sqlite_file_name}"


def _normalizar_url(url: str) -> str:
    """Adapta URLs de Postgres al driver psycopg usado por SQLAlchemy."""
    url = url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if DATABASE_URL:
    engine = create_engine(_normalizar_url(DATABASE_URL), pool_pre_ping=True)
else:
    engine = create_engine(sqlite_url, connect_args={"check_same_thread": False})


def create_db_and_tables():
    SQLModel.metadata.create_all(engine)
    # create_all no agrega columnas a tablas existentes: migracion manual solo para SQLite
    if engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            for tabla in ("conversacion", "mensaje"):
                cols = [r[1] for r in conn.execute(text(f"PRAGMA table_info({tabla})"))]
                if "usuario_id" not in cols:
                    conn.execute(text(f"ALTER TABLE {tabla} ADD COLUMN usuario_id INTEGER REFERENCES usuario(id)"))
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(mensaje)"))]
            if "tipo" not in cols:
                conn.execute(text("ALTER TABLE mensaje ADD COLUMN tipo VARCHAR DEFAULT 'texto' NOT NULL"))
            if "imagen_path" not in cols:
                conn.execute(text("ALTER TABLE mensaje ADD COLUMN imagen_path VARCHAR"))

# ---------- Autenticacion ----------
SECRET_FILE = ".auth_secret"
TOKEN_TTL = 60 * 60 * 24 * 7  # 7 dias

def _load_secret() -> bytes:
    env = os.environ.get("AUTH_SECRET")
    if env:
        return env.encode()
    if not os.path.exists(SECRET_FILE):
        with open(SECRET_FILE, "w") as f:
            f.write(secrets.token_hex(32))
    with open(SECRET_FILE) as f:
        return f.read().strip().encode()

SECRET = _load_secret()
