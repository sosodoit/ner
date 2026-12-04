# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: PostgreSQL 연결 설정
# * 설명: 공통 PostgreSQL 연결 함수
# ***************************************************
import psycopg
from psycopg.rows import tuple_row

from src.config.postgre_connection_info import get_postgre_conninfo


def get_postgre_connect(*, row_factory=tuple_row):
    return psycopg.connect(get_postgre_conninfo(), row_factory=row_factory)
