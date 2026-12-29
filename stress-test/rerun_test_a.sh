#!/usr/bin/env bash
# Rifà le corse 2-6 del Test A. Da lanciare sul PC, nella cartella stress-test.
set -euo pipefail

URL="${URL:-https://192.168.1.111:8443}"
MAC="${MAC:-greg@192.168.1.111}"
OUT="rerun_$(date +%Y%m%d_%H%M)"
RUNS=("2 83" "3 83" "4 166" "5 415" "6 830")   # "numero tasso"

# Esegue un comando sul Mac (PATH esplicito: la shell SSH non interattiva lo ha ridotto)
mac() { ssh -o BatchMode=yes "$MAC" "export PATH=/usr/local/bin:/opt/homebrew/bin:\$HOME/.docker/bin:\$PATH; $1"; }

login() {
  TOKEN=$(curl -sk --fail -X POST "$URL/api/login" -H 'Content-Type: application/json' \
      -d "{\"username\":\"neuro1\",\"password\":\"$PW\"}" \
    | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')
  export TOKEN
  local code
  code=$(curl -sk -o /dev/null -w '%{http_code}' -X POST "$URL/api/predict" \
    -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d @payload.json)
  [[ $code == 200 ]] || { echo "Predizione di prova: HTTP $code" >&2; return 1; }
}

# Controlli preliminari
for f in scenario.lua payload.json; do [[ -f $f ]] || { echo "Manca $f" >&2; exit 1; }; done
command -v wrk2 >/dev/null || { echo "wrk2 non trovato" >&2; exit 1; }
mac "kubectl get pods -n scc" || { echo "SSH o kubectl sul Mac non funzionano" >&2; exit 1; }
read -r -s -p "Password di neuro1: " PW; echo
login
mkdir -p "$OUT"

# Condizioni della sessione (sezione 8 della relazione)
{
  date
  echo "commit: $(git rev-parse --short HEAD)"
  mac "docker info --format 'Docker: CPU={{.NCPU}} MEM={{.MemTotal}}'; kubectl get deploy,hpa,netpol -n scc"
} > "$OUT/condizioni.txt"

for i in "${!RUNS[@]}"; do
  read -r n r <<< "${RUNS[$i]}"
  echo "== run $n, R$r, $(date +%T)"

  # Stato iniziale pulito: riavvio di kindnet e pod pronti
  mac "kubectl rollout restart ds/kindnet -n kube-system && kubectl rollout status ds/kindnet -n kube-system --timeout=180s"
  mac "for d in nginx auth panels prediction; do kubectl rollout status deploy/\$d -n scc --timeout=180s || exit 1; done"
  sleep 30
  login   # token nuovo: scade dopo 60 minuti

  wrk2 -t2 -c50 -d300s -R"$r" --latency -s scenario.lua "$URL" -- mix | tee "$OUT/A_mix_R${r}_run$n.txt"

  # Evidenze subito dopo il carico
  {
    echo "errori netlink kindnet:"
    mac "kubectl logs -n kube-system -l app=kindnet --since=7m --tail=-1 | grep -c 'netlink send' || true"
    mac "kubectl get pods -n scc; kubectl top pods -n scc; kubectl top nodes" || true
  } > "$OUT/stato_run$n.txt"

  if (( i < ${#RUNS[@]} - 1 )); then sleep 240; fi
done

# Riepilogo
echo "file,req_s,p50,p99,errori_%" | tee "$OUT/riepilogo.csv"
for f in "$OUT"/A_mix_*.txt; do
  awk -v f="${f##*/}" '
    $1 == "50.000%" { p50 = $2 }
    $1 == "99.000%" { p99 = $2 }
    /requests in/   { tot = $1 }
    /Non-2xx/       { err += $NF }
    /Socket errors/ { gsub(/,/, ""); err += $4 + $6 + $8 + $10 }
    /Requests\/sec/ { rps = $2 }
    END { printf "%s,%s,%s,%s,%.2f\n", f, rps, p50, p99, tot ? 100 * err / tot : 100 }
  ' "$f" | tee -a "$OUT/riepilogo.csv"
done
echo "Risultati in $OUT/"
