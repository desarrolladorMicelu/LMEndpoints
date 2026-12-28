#!/bin/sh
set -e

echo "Aplicando migraciones de base de datos..."
alembic upgrade head

echo "Iniciando LM Dermatológica Integration (REST + MCP)..."
exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port "${PORT:-3000}"
