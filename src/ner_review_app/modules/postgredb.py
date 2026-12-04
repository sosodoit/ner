# -*- coding: utf-8 -*-
"""검수 화면용 PostgreSQL 연결과 조회 풀."""
import streamlit as st
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from src.config.postgre_connection_info import get_postgre_conninfo
from src.config.postgredb import get_postgre_connect as connect


def get_postgre_connect():
    """검수 화면용 PostgreSQL 연결을 반환합니다."""
    connection = connect()
    connection.row_factory = dict_row
    return connection


def _configure_read_connection(connection):
    connection.read_only = True


@st.cache_resource(max_entries=1, show_spinner=False, on_release=ConnectionPool.close)
def _review_read_pool(conninfo):
    return ConnectionPool(conninfo, kwargs={'row_factory': dict_row}, open=True,
                          min_size=1, max_size=4, max_idle=60, timeout=5,
                          configure=_configure_read_connection, check=ConnectionPool.check_connection)


def get_review_read_connection():
    """짧은 조회 트랜잭션에 전용 연결을 빌린다."""
    return _review_read_pool(get_postgre_conninfo()).connection()
