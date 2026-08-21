#!/usr/bin/env python3
"""Smoke-check PostgreSQL connectivity (psycopg 3, env-based — no secrets in file).

Usage:
  export STOCKFLOW_DB_HOST='your-cluster-endpoint.ap-south-1.rds.amazonaws.com'
  export STOCKFLOW_DB_PORT='5432'
  export STOCKFLOW_DB_NAME='postgres'
  export STOCKFLOW_DB_USER='postgres_stock'
  export STOCKFLOW_DB_PASSWORD='...'   # from Secrets Manager, not committed
  .venv/bin/python scripts/db_check.py
"""

from __future__ import annotations

import os
import sys

import psycopg


def main() -> int:
    host = os.environ.get("STOCKFLOW_DB_HOST", "").strip()
    port = os.environ.get("STOCKFLOW_DB_PORT", "5432").strip()
    name = os.environ.get("STOCKFLOW_DB_NAME", "postgres").strip()
    user = os.environ.get("STOCKFLOW_DB_USER", "").strip()
    password = os.environ.get("STOCKFLOW_DB_PASSWORD", "")

    missing = [k for k, v in [
        ("STOCKFLOW_DB_HOST", host),
        ("STOCKFLOW_DB_USER", user),
        ("STOCKFLOW_DB_PASSWORD", password),
    ] if not v]
    if missing:
        print("Missing env:", ", ".join(missing), file=sys.stderr)
        return 2

    conninfo = (
        f"host={host} port={port} dbname={name} user={user} "
        f"password={password} connect_timeout=8 sslmode=require"
    )
    print(f"Connecting {user}@{host}:{port}/{name} ...")
    try:
        with psycopg.connect(conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT version(), current_database(), current_user, now()")
                version, db, who, now = cur.fetchone()
        print("OK")
        print("  version :", version)
        print("  database:", db)
        print("  user    :", who)
        print("  server  :", now)
        return 0
    except psycopg.OperationalError as exc:
        print("CONNECT FAILED:", exc, file=sys.stderr)
        print(
            "\nAurora is private: run this from ECS/EC2 in the same VPC (or VPN/SSM).\n"
            "Check security group, STOCKFLOW_DB_* env, and sslmode=require.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
