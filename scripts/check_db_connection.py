"""Diagnóstico: para onde o Django liga e o que existe na BD."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sac_base.settings")

import django

django.setup()

from django.conf import settings
from django.db import connection

db = settings.DATABASES["default"]
print("=== Django DATABASES['default'] ===")
for key in ("ENGINE", "NAME", "USER", "HOST", "PORT"):
    val = db.get(key, "")
    print(f"  {key}: {val}")
pwd = db.get("PASSWORD")
print(f"  PASSWORD: {'omitida' if pwd is None else f'(len={len(str(pwd))})'}")

print("\n=== Variáveis de ambiente (DB) ===")
for name in (
    "BANCO_DE_DADOS",
    "BANCO_DE_DADOS2",
    "DATABASE_URL",
    "DJANGO_USE_LOCAL_DB",
    "DJANGO_DB_NAME",
    "DJANGO_DB_USER",
    "DJANGO_DB_HOST",
    "DJANGO_DB_PORT",
    "DJANGO_SETTINGS_MODULE",
):
    val = os.environ.get(name)
    if name in ("BANCO_DE_DADOS", "BANCO_DE_DADOS2", "DATABASE_URL") and val:
        val = re.sub(r":([^:@/]+)@", ":***@", val)
    print(f"  {name}: {val!r}")

print("\n=== Ligação real PostgreSQL ===")
with connection.cursor() as c:
    c.execute(
        "SELECT current_database(), inet_server_addr(), inet_server_port(), version()"
    )
    row = c.fetchone()
    print(f"  database: {row[0]}")
    print(f"  server_addr: {row[1]}")
    print(f"  server_port: {row[2]}")
    print(f"  version: {str(row[3])[:100]}")

    c.execute(
        "SELECT COUNT(*) FROM pg_tables WHERE schemaname = 'public'"
    )
    n_tables = c.fetchone()[0]
    print(f"  total tabelas (public): {n_tables}")

    c.execute(
        """
        SELECT tablename FROM pg_tables
        WHERE schemaname = 'public'
        ORDER BY tablename
        """
    )
    tables = [r[0] for r in c.fetchall()]
    if tables:
        print(f"  tabelas: {', '.join(tables[:40])}")
        if len(tables) > 40:
            print(f"  ... (+{len(tables) - 40})")

    if "django_migrations" in tables:
        c.execute(
            "SELECT app, name FROM django_migrations WHERE app = 'filial' ORDER BY id"
        )
        print("  django_migrations (filial):", c.fetchall())
