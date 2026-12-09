#!/usr/bin/env python3
"""
Alterna o alvo da BD Django: local (DJANGO_USE_LOCAL_DB=1) ou produção
(BANCO_DE_DADOS2 neste projeto, com DJANGO_USE_LOCAL_DB=0).

Uso:
  python scripts/db_target.py local [--] [comando...]
  python scripts/db_target.py prod-check [--] [comando...]
  python scripts/db_target.py prod-check --allow-write [--] [comando...]

Sem comando extra, corre scripts/check_db_connection.py.

Wrappers:
  scripts/db-local
  scripts/db-prod-check
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECK_DB = ROOT / "scripts" / "check_db_connection.py"

# manage.py / django-admin: destrutivos ou mutáveis — bloqueados em prod-check
# salvo com --allow-write.
PROD_BLOCKED_MANAGE_CMDS = frozenset(
    {
        "migrate",
        "makemigrations",
        "flush",
        "loaddata",
        "sqlflush",
        "sqlmigrate",
        "squashmigrations",
        "createsuperuser",
        "changepassword",
        "remove_stale_contenttypes",
        "clearsessions",
        "createcachetable",
        "optimizemigration",
    }
)

# Sem --allow-write, só estes subcomandos manage.py / atalhos são aceites em prod.
PROD_ALLOWED_MANAGE_CMDS = frozenset(
    {
        "check",
        "dbshell",
        "shell",
        "showmigrations",
        "inspectdb",
        "diffsettings",
        "sendtestemail",
    }
)


def _mask_db_url(url: str) -> str:
    return re.sub(r":([^:@/]+)@", ":***@", url)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    # REMAINDER engole opções depois do positional `target`; extrair --allow-write
    # antes do argparse (ex.: prod-check --allow-write python script.py).
    raw = list(argv)
    allow_write = False
    if "--allow-write" in raw:
        allow_write = True
        raw = [a for a in raw if a != "--allow-write"]

    parser = argparse.ArgumentParser(
        prog="db_target",
        description=(
            "Corre um comando com DJANGO_USE_LOCAL_DB forçado "
            "(local=1, prod-check=0)."
        ),
    )
    parser.add_argument(
        "target",
        choices=("local", "prod-check"),
        help=(
            "local: Postgres DJANGO_DB_*; "
            "prod-check: BANCO_DE_DADOS2 (produção deste projeto)"
        ),
    )
    parser.add_argument(
        "--allow-write",
        action="store_true",
        default=False,
        help=(
            "Só em prod-check: permite comandos mutáveis "
            "(migrate, flush, loaddata, …). Use com extremo cuidado."
        ),
    )
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Comando a executar (default: check_db_connection.py)",
    )
    args = parser.parse_args(raw)
    if allow_write:
        args.allow_write = True
    return args


def _normalize_command(raw: list[str]) -> list[str]:
    cmd = list(raw)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        return [sys.executable, str(CHECK_DB)]
    return cmd


def _manage_subcommand(cmd: list[str]) -> str | None:
    """Devolve o subcomando se cmd for manage.py / django-admin …"""
    if not cmd:
        return None
    joined = " ".join(cmd)
    # python manage.py X / ./manage.py X / django-admin X
    for i, part in enumerate(cmd):
        base = Path(part).name
        if base in ("manage.py", "django-admin", "django-admin.py"):
            if i + 1 < len(cmd) and not cmd[i + 1].startswith("-"):
                return cmd[i + 1]
            return None
        if part.endswith("manage.py") and i + 1 < len(cmd):
            nxt = cmd[i + 1]
            if not nxt.startswith("-"):
                return nxt
    # atalho: migrate / shell / … como primeiro token
    first = Path(cmd[0]).name
    if first in PROD_BLOCKED_MANAGE_CMDS or first in PROD_ALLOWED_MANAGE_CMDS:
        return first
    if "manage.py" in joined:
        # fallback frágil já coberto acima
        pass
    return None


def _is_check_db_script(cmd: list[str]) -> bool:
    return any(Path(p).name == "check_db_connection.py" for p in cmd)


def _guard_prod_command(cmd: list[str], allow_write: bool) -> None:
    if allow_write:
        print(
            "AVISO: --allow-write activo — comandos mutáveis na BD de "
            "produção estão permitidos neste processo.",
            file=sys.stderr,
        )
        return

    if _is_check_db_script(cmd):
        return

    sub = _manage_subcommand(cmd)
    if sub is not None:
        if sub in PROD_BLOCKED_MANAGE_CMDS:
            raise SystemExit(
                f"Recusado em prod-check: subcomando '{sub}' altera a BD. "
                f"Use BD local (db-local) ou, só se tiver certeza absoluta, "
                f"--allow-write."
            )
        if sub in PROD_ALLOWED_MANAGE_CMDS:
            if sub in {"shell", "dbshell"}:
                print(
                    "AVISO: sessão interactiva na BD de PRODUÇÃO "
                    "(leitura preferível; evite writes).",
                    file=sys.stderr,
                )
            return
        raise SystemExit(
            f"Recusado em prod-check: subcomando manage.py '{sub}' "
            f"não está na lista de verificação. "
            f"Permitidos: {', '.join(sorted(PROD_ALLOWED_MANAGE_CMDS))}. "
            f"Ou passe --allow-write."
        )

    # Comando arbitrário (psql, python -c, …)
    raise SystemExit(
        "Recusado em prod-check: comando arbitrário sem --allow-write. "
        "Sem argumentos corre o diagnóstico; ou use "
        "manage.py shell/dbshell/showmigrations/check/… "
        "Para outro comando: --allow-write (cuidado)."
    )


def _prepare_env(target: str) -> dict[str, str]:
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = env.get(
        "DJANGO_SETTINGS_MODULE", "sac_base.settings"
    )
    if target == "local":
        env["DJANGO_USE_LOCAL_DB"] = "1"
    else:
        env["DJANGO_USE_LOCAL_DB"] = "0"
        # Neste projeto a produção de verificação é BANCO_DE_DADOS2
        # (BANCO_DE_DADOS no Windows pode apontar ao ERP).
        bd2 = (env.get("BANCO_DE_DADOS2") or "").strip()
        if bd2:
            env["BANCO_DE_DADOS"] = bd2
        elif not (env.get("BANCO_DE_DADOS") or env.get("DATABASE_URL")):
            raise SystemExit(
                "prod-check: BANCO_DE_DADOS2 (ou BANCO_DE_DADOS/DATABASE_URL) "
                "em falta no ambiente."
            )
    return env


def _banner(target: str, env: dict[str, str], cmd: list[str]) -> None:
    use_local = env.get("DJANGO_USE_LOCAL_DB") == "1"
    if use_local:
        host = env.get("DJANGO_DB_HOST", "localhost")
        name = env.get("DJANGO_DB_NAME", "sac-base")
        label = f"LOCAL  host={host} db={name}"
    else:
        url = env.get("BANCO_DE_DADOS") or env.get("DATABASE_URL") or ""
        label = f"PRODUÇÃO  {_mask_db_url(url)}"
    print(f"[db_target] alvo={target} → {label}", file=sys.stderr)
    print(f"[db_target] cmd: {' '.join(cmd)}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    if args.allow_write and args.target != "prod-check":
        raise SystemExit("--allow-write só faz sentido com alvo prod-check.")

    cmd = _normalize_command(args.command)
    if args.target == "prod-check":
        _guard_prod_command(cmd, allow_write=args.allow_write)

    env = _prepare_env(args.target)
    _banner(args.target, env, cmd)

    # Preferir executável explícito; se for script .py sem interpretador, prefixar.
    if len(cmd) == 1 and cmd[0].endswith(".py") and not shutil.which(cmd[0]):
        script = Path(cmd[0])
        if not script.is_file():
            script = ROOT / cmd[0]
        if script.is_file():
            cmd = [sys.executable, str(script)]

    try:
        completed = subprocess.run(cmd, cwd=str(ROOT), env=env, check=False)
    except FileNotFoundError as exc:
        raise SystemExit(f"Comando não encontrado: {cmd[0]}") from exc
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
