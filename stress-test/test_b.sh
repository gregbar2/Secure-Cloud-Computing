#!/usr/bin/env bash
# Test B: capacità massima e collo di bottiglia, repliche fisse. Da lanciare sul PC in stress-test/.
set -euo pipefail

URL="${URL:?imposta URL, es. https://IP:8443}"
MAC="${MAC:?imposta MAC, es. greg@IP}"
SCENARIO="${SCENARIO:-mix}"
OUT="testB_$(date +%Y%m%d_%H%M)"
MON=""
REMOTE_PATH='export PATH=$HOME/.docker/bin:/usr/local/bin:/opt/homebrew/bin:$PATH;'

mac() { ssh -n -o BatchMode=yes "$MAC" "$REMOTE_PATH $1"; }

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

# Ferma il monitor e ripristina gli HPA, anche in caso di errore o Ctrl+C
cleanup() {
  [[ -n $MON ]] && kill "$MON" 2>/dev/null || true
  echo "Ripristino HPA..."
  ssh -o BatchMode=yes "$MAC" "$REMOTE_PATH kubectl apply -f -" < "$OUT/hpa_backup.json" \
    || echo "ATTENZIONE: HPA non ripristinati. Backup: $OUT/hpa_backup.json" >&2
}

# Controlli preliminari
for f in scenario.lua payload.json; do [[ -f $f ]] || { echo "Manca $f" >&2; exit 1; }; done
command -v wrk >/dev/null || { echo "wrk non installato: sudo apt install -y wrk" >&2; exit 1; }
read -r -s -p "Password di neuro1: " PW; echo
login
mkdir -p "$OUT"

# Backup degli HPA (senza i metadati che ostacolano il ripristino)
mac "kubectl get hpa -n scc -o json" | python3 -c '
import json, sys
d = json.load(sys.stdin)
if not d["items"]:
    sys.exit("Nessun HPA nel cluster: ripristinali prima di lanciare il test")
for i in d["items"]:
    i.pop("status", None)
    for k in ("uid", "resourceVersion", "creationTimestamp"):
        i["metadata"].pop(k, None)
json.dump(d, sys.stdout)
' > "$OUT/hpa_backup.json"
trap cleanup EXIT

# Repliche fisse
mac "kubectl delete hpa --all -n scc && kubectl scale deploy auth panels prediction -n scc --replicas=2"

# Condizioni della sessione, compresi i limiti di CPU di ogni container
{
  date
  echo "commit: $(git rev-parse --short HEAD)"
  echo "scenario: $SCENARIO"
  mac "docker info --format 'Docker: CPU={{.NCPU}} MEM={{.MemTotal}}'"
  mac "kubectl get deploy,netpol -n scc"
  mac "kubectl get pods -n scc -o jsonpath='{range .items[*]}{.metadata.name}{\" \"}{.spec.containers[*].resources}{\"\\n\"}{end}'"
} > "$OUT/condizioni.txt"

run_level() {   # $1 = connessioni, $2 = ripetizione
  local c=$1 rep=$2 name="B_${SCENARIO}_c$1_r$2"
  echo "== c=$c, ripetizione $rep, $(date +%T)"
  mac "kubectl rollout restart ds/kindnet -n kube-system && kubectl rollout status ds/kindnet -n kube-system --timeout=180s"
  mac "for d in nginx auth panels prediction; do kubectl rollout status deploy/\$d -n scc --timeout=180s || exit 1; done"
  sleep 15
  login

  # CPU di pod e nodi ogni 10 s, durante il carico
  ( while true; do
      date +%T
      mac "kubectl top pods -n scc --no-headers; kubectl top nodes --no-headers" || true
      sleep 10
    done ) > "$OUT/$name.top.log" 2>&1 &
  MON=$!

  wrk -t4 -c"$c" -d120s --latency -s scenario.lua "$URL" -- "$SCENARIO" | tee "$OUT/$name.txt"

  kill "$MON" 2>/dev/null || true
  wait "$MON" 2>/dev/null || true
  MON=""
  sleep 30
}

summary() {
  python3 - "$OUT" <<'PY' | tee "$OUT/riepilogo.txt"
import glob, os, re, statistics, sys
out = sys.argv[1]
levels = {}
for f in glob.glob(os.path.join(out, "B_*_r*.txt")):
    c = int(re.search(r"_c(\d+)_r", f).group(1))
    t = open(f).read()
    tot = int(re.search(r"(\d+) requests in", t).group(1))
    rps = float(re.search(r"Requests/sec:\s+([\d.]+)", t).group(1))
    p99 = re.search(r"^\s+99%\s+(\S+)", t, re.M).group(1)
    err = sum(map(int, re.findall(r"Non-2xx or 3xx responses: (\d+)", t)))
    s = re.search(r"Socket errors: connect (\d+), read (\d+), write (\d+), timeout (\d+)", t)
    err += sum(map(int, s.groups())) if s else 0
    levels.setdefault(c, []).append((rps, 100 * err / max(tot, 1), p99))
print("conn  req/s mediana (min-max)   errori% max   p99 delle corse")
for c, v in sorted(levels.items()):
    r = [x[0] for x in v]
    print(f"{c:4}  {statistics.median(r):8.1f} ({min(r):.1f}-{max(r):.1f})   "
          f"{max(x[1] for x in v):8.2f}      {', '.join(x[2] for x in v)}")

# picco di CPU (millicore) per pod, per livello
print("\nPicco CPU per pod (m)")
for c in sorted(levels):
    peak = {}
    for f in glob.glob(os.path.join(out, f"B_*_c{c}_r*.top.log")):
        for pod, m in re.findall(r"^(\S+-\S+)\s+(\d+)m\s+\d+Mi\s*$", open(f).read(), re.M):
            peak[pod] = max(peak.get(pod, 0), int(m))
    top = sorted(peak.items(), key=lambda x: -x[1])[:5]
    print(f"c={c}: " + ", ".join(f"{p}={m}" for p, m in top))
PY
}

# Sequenze intere ripetute tre volte
for rep in 1 2 3; do
  for c in 10 50 100 200 400; do run_level "$c" "$rep"; done
done

# Se a 400 connessioni gli errori restano entro lo 0,5%, aggiunge il livello 800
summary >/dev/null
if awk '$1 == 400 { exit !($4 <= 0.5) }' "$OUT/riepilogo.txt"; then
  for rep in 1 2 3; do run_level 800 "$rep"; done
fi

summary
echo "Risultati in $OUT/"
