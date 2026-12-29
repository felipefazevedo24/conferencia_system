#!/bin/bash
# Backup diário do MySQL do Sync no PythonAnywhere (tarefa agendada).
#
# A senha NÃO fica aqui: o mysqldump lê do ~/.my.cnf (chmod 600). A tarefa
# agendada não enxerga as variáveis do arquivo WSGI, então nada de
# DATABASE_URL neste script.
#
# Uso na aba Tasks (Daily):
#   bash /home/felipefazevedo/conferencia_system/scripts/backup_mysql.sh
set -euo pipefail

USUARIO="felipefazevedo"
BANCO="${USUARIO}\$sync"
HOST="${USUARIO}.mysql.pythonanywhere-services.com"
PASTA="$HOME/backups/mysql"
DIAS=7   # quantos backups diários manter (o disco do PythonAnywhere é pequeno)

mkdir -p "$PASTA"
ARQUIVO="$PASTA/sync_$(date -u +%Y-%m-%d_%H%M).sql.gz"
PARCIAL="$ARQUIVO.parcial"

# --single-transaction: cópia consistente sem travar as tabelas do site.
# Grava em .parcial e só renomeia no fim: um dump que falhou no meio nunca
# vira "o backup de hoje".
if mysqldump -u "$USUARIO" -h "$HOST" \
        --single-transaction --quick --routines \
        --set-gtid-purged=OFF --no-tablespaces --column-statistics=0 \
        "$BANCO" | gzip > "$PARCIAL"; then
    mv "$PARCIAL" "$ARQUIVO"
else
    rm -f "$PARCIAL"
    echo "ERRO: backup do MySQL falhou em $(date -u)" >&2
    exit 1
fi

# Só apaga os antigos depois que o de hoje deu certo.
find "$PASTA" -name 'sync_*.sql.gz' -mtime +"$((DIAS - 1))" -delete

echo "OK: $ARQUIVO ($(du -h "$ARQUIVO" | cut -f1))"
ls -1t "$PASTA" | head -n "$DIAS"
