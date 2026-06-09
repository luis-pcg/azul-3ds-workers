#!/bin/bash
# Réplica del bug 3DS multi-worker de payment_azul_webservices.
#
# Flujo por intento:
#   1. GET /azul_repro/start      -> worker A siembra la sesión 3DS (pyazul session_store)
#   2. GET /azul_repro/challenge  -> simula el callback del ACS con el CRes
# Si el challenge cae en un worker distinto -> AzulError "No session data found
# for session_id" (el error exacto de producción).

BASE="${BASE:-http://localhost:8095}"
MAX_ATTEMPTS="${MAX_ATTEMPTS:-30}"
CHALLENGES_PER_ATTEMPT="${CHALLENGES_PER_ATTEMPT:-12}"

jqget() { python3 -c "import sys,json;print(json.load(sys.stdin).get('$1',''))"; }

echo "== Réplica bug 3DS multi-worker (base: $BASE) =="
echo

for attempt in $(seq 1 "$MAX_ATTEMPTS"); do
    start_json=$(curl -s --max-time 10 "$BASE/azul_repro/start")
    if [ -z "$start_json" ]; then
        echo "Intento $attempt: sin respuesta de /azul_repro/start (¿Odoo listo?)"
        sleep 2
        continue
    fi
    start_pid=$(echo "$start_json" | jqget pid)
    secure_id=$(echo "$start_json" | jqget secure_id)
    echo "Intento $attempt: pago iniciado en worker PID=$start_pid secure_id=$secure_id"

    for i in $(seq 1 "$CHALLENGES_PER_ATTEMPT"); do
        # Conexión nueva por request (sin keep-alive) para que el OS balancee
        ch_json=$(curl -s --max-time 10 -H 'Connection: close' \
            "$BASE/azul_repro/challenge?secure_id=$secure_id")
        ch_pid=$(echo "$ch_json" | jqget pid)
        reproduced=$(echo "$ch_json" | jqget reproduced)

        if [ "$reproduced" = "True" ] || [ "$reproduced" = "true" ]; then
            error=$(echo "$ch_json" | jqget error)
            echo
            echo "  ✗ challenge #$i atendido por worker PID=$ch_pid (inició PID=$start_pid)"
            echo
            echo "================ BUG REPRODUCIDO ================"
            echo "Pago iniciado en worker:    PID $start_pid"
            echo "Callback CRes atendido por: PID $ch_pid"
            echo "Error pyazul (igual que producción):"
            echo "  $error"
            echo "================================================="
            exit 0
        else
            echo "  ✓ challenge #$i atendido por worker PID=$ch_pid -> sesión encontrada, APROBADA (mismo worker)"
        fi
    done
    echo "  (todos los challenges cayeron en el mismo worker, reintento)"
done

echo
echo "No se reprodujo en $MAX_ATTEMPTS intentos. Sube CHALLENGES_PER_ATTEMPT o revisa workers."
exit 1
