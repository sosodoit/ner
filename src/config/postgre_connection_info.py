# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: PostgreSQL 접속 정보
# * 작성일: 2026-12-05
# * 설명: 공통 환경 설정에서 PostgreSQL 접속 문자열 생성
# ***************************************************
import os
from pathlib import Path

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo


BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env")


def get_postgre_conninfo():
    dsn = os.getenv("POSTGRES_DSN")
    if dsn:
        return dsn

    return make_conninfo(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=os.getenv("POSTGRES_PORT", "5432"),
        dbname=os.getenv("POSTGRES_DB"),
        user=os.getenv("POSTGRES_USER"),
        password=os.getenv("POSTGRES_PASSWORD"),
    )
