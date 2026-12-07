#!/usr/bin/env bash
# Captura de Instagram y TikTok de Comapan en el OptiPlex, sin Apify (Kevin, 6-dic-2026).
# Copia instalada en ~/ops/comapan/captura.sh. Documentación: docs/RUNBOOK.md «Fuente OptiPlex (IG y TikTok)».
#   captura.sh                    mes actual (Bogotá) + el anterior si es día 1-7 (igual que la ingesta)
#   captura.sh 2026-11 2026-12    meses dados
#   captura.sh ... --subir        además: commit de datos_internos/ y miniaturas y push de la rama del repo
#                                 (sin --subir no sube nada: modo prueba)
# Repo: $COMAPAN_REPO (por defecto la copia de trabajo de la rama de prueba ~/repos/comapan-optiplex-wt).
set -uo pipefail
export PATH="$HOME/.local/bin:$PATH" PYTHONIOENCODING=utf-8
REPO="${COMAPAN_REPO:-$HOME/repos/comapan-optiplex-wt}"
LOG="$HOME/logs/comapan-captura.log"; mkdir -p "$HOME/logs"
SUBIR=0; PER=()
for a in "$@"; do case $a in --subir) SUBIR=1;; *) PER+=("$a");; esac; done
if [ ${#PER[@]} -eq 0 ]; then
  HOY=$(TZ=America/Bogota date +%F); PER=("${HOY:0:7}")
  [ "$((10#${HOY:8:2}))" -le 7 ] && PER=("$(date -d "${HOY:0:7}-01 -1 month" +%Y-%m)" "${PER[@]}")
fi
cd "$REPO" || exit 1
echo "[$(date '+%F %T')] === captura Comapan ${PER[*]} (subir=$SUBIR, rama $(git branch --show-current))" >> "$LOG"
git pull -q --ff-only || echo "[$(date '+%F %T')] aviso: no se pudo actualizar el repo" >> "$LOG"
python3 scripts/captura_optiplex.py "${PER[@]}" 2>&1 | tee -a "$LOG"; rc=${PIPESTATUS[0]}
if [ "$rc" != 0 ]; then
  [ $SUBIR = 1 ] && { "$HOME/ops/avisar.sh" "⚠️ Comapan: la captura de IG/TikTok del OptiPlex falló ($(tail -1 "$LOG" | cut -c1-200)). No se sube nada." || true; }
  exit "$rc"
fi
if [ $SUBIR = 1 ]; then
  git add datos_internos assets/thumbs
  git diff --quiet --cached && { echo "sin cambios" | tee -a "$LOG"; exit 0; }
  git commit -q -m "Captura OptiPlex IG/TikTok ${PER[*]} ($(date +%F))" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
  { git pull -q --rebase && git push -q; } || { "$HOME/ops/avisar.sh" "⚠️ Comapan: no se pudo subir la captura de IG/TikTok" || true; exit 1; }
  echo "[$(date '+%F %T')] captura subida: $(git log --oneline -1)" >> "$LOG"
fi
