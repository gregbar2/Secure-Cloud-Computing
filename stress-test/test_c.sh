#!/usr/bin/env bash
# Test C: effetto dell'HPA su prediction (2 fisse, 6 fisse, HPA 2-6). Da lanciare sul PC in stress-test/.
set -euo pipefail

URL="${URL:?imposta URL, es. https://IP:8443}"
MAC="${MAC:?imposta MAC, es. greg@IP}"
SCENARIO="${SCENARIO:-predict}"
HPA_FILE="${HPA_FILE:-../k8s/hpa-prediction.yaml}"
REPS="${REPS:-1}"
DURATION="${DURATION:-300}"
PAUSE="${PAUSE:-300}"
OUT="testC_$(date +%Y%m%d_%H%M)"
MON=""
WATCH=""
REMOTE_PATH='export PATH=$HOME/.docker/bin:/usr/local/bin:/opt/homebrew/bin:$PATH;'

mac() { ssh -n -o BatchMode=yes "$MAC" "$REMOTE_PATH $1"; }
mac_apply() { ssh -o BatchMode=yes "$MAC" "$REMOTE_PATH kubectl apply -n scc -f -"; }   # manifest da stdin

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

stop_monitors() {
  local p
  for p in $MON $WATCH; do kill "$p" 2>/dev/null || true; wait "$p" 2>/dev/null || true; done
  MON=""; WATCH=""
}

# Ripristina repliche e HPA, anche in caso di errore o Ctrl+C
cleanup() {
  stop_monitors
  echo "Ripristino repliche e HPA..."
  mac "kubectl delete hpa --all -n scc" || true
  while read -r d n; do
    mac "kubectl scale deploy $d -n scc --replicas=$n" || echo "ATTENZIONE: repliche di $d non ripristinate ($n)" >&2
  done < "$OUT/repliche_iniziali.txt"
  mac_apply < "$OUT/hpa_backup.json" \
    || echo "ATTENZIONE: HPA non ripristinati. Backup: $OUT/hpa_backup.json" >&2
}

# Controlli preliminari
for f in scenario.lua payload.json "$HPA_FILE"; do [[ -f $f ]] || { echo "Manca $f" >&2; exit 1; }; done
command -v wrk >/dev/null || { echo "wrk non installato: sudo apt install -y wrk" >&2; exit 1; }
read -r -s -p "Password di neuro1: " PW; echo
login
mkdir -p "$OUT"

# Backup di HPA e repliche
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
for d in auth panels prediction; do
  n=$(mac "kubectl get deploy $d -n scc -o jsonpath='{.spec.replicas}'")
  echo "$d $n"
done > "$OUT/repliche_iniziali.txt"
trap cleanup EXIT

mac "kubectl delete hpa --all -n scc && kubectl scale deploy auth panels prediction -n scc --replicas=2"

{
  date
  echo "commit: $(git rev-parse --short HEAD)"
  echo "scenario: $SCENARIO, durata: ${DURATION}s, pausa: ${PAUSE}s, ripetizioni: $REPS"
  mac "docker info --format 'Docker: CPU={{.NCPU}} MEM={{.MemTotal}}'"
  mac "kubectl get deploy,netpol -n scc"
  mac "kubectl get pods -n scc -o jsonpath='{range .items[*]}{.metadata.name}{\" \"}{.spec.containers[*].resources}{\"\\n\"}{end}'"
  echo "HPA applicato nella configurazione hpa:"; cat "$HPA_FILE"
} > "$OUT/condizioni.txt"

# Aspetta che prediction abbia esattamente $1 repliche, tutte pronte
wait_replicas() {
  local want=$1 i got
  for i in $(seq 60); do
    got=$(mac "kubectl get deploy prediction -n scc -o jsonpath='{.spec.replicas} {.status.replicas} {.status.readyReplicas}'")
    [[ $got == "$want $want $want" ]] && return 0
    sleep 10
  done
  echo "prediction non è arrivato a $want repliche pronte (stato: $got)" >&2
  return 1
}

run_level() {   # $1 = configurazione, $2 = connessioni, $3 = ripetizione
  local cfg=$1 c=$2 rep=$3 name="C_$1_c$2_r$3"
  echo "== $cfg, c=$c, ripetizione $rep, $(date +%T)"
  mac "kubectl rollout restart ds/kindnet -n kube-system && kubectl rollout status ds/kindnet -n kube-system --timeout=180s"
  mac "for d in nginx auth panels prediction; do kubectl rollout status deploy/\$d -n scc --timeout=180s || exit 1; done"
  if [[ $cfg == fisse6 ]]; then wait_replicas 6; else wait_replicas 2; fi
  sleep 15
  login

  # CPU di pod e nodi ogni 10 s, durante il carico
  ( while true; do
      date +%T
      mac "kubectl top pods -n scc --no-headers; kubectl top nodes --no-headers" || true
      sleep 10
    done ) > "$OUT/$name.top.log" 2>&1 &
  MON=$!

  # Repliche di prediction ogni 5 s, durante il carico e la pausa: epoch desiderate pronte
  ( while true; do
      r=$(mac "kubectl get deploy prediction -n scc -o jsonpath='{.spec.replicas} {.status.readyReplicas}'") \
        && echo "$(date +%s) $r"
      [[ $cfg == hpa ]] && { mac "kubectl get hpa -n scc --no-headers" | sed "s/^/$(date +%s) /" >> "$OUT/$name.hpa.log" || true; }
      sleep 5
    done ) > "$OUT/$name.repliche.log" 2>/dev/null &
  WATCH=$!

  local start end
  start=$(date +%s)
  wrk -t4 -c"$c" -d"${DURATION}s" --latency -s scenario.lua "$URL" -- "$SCENARIO" | tee "$OUT/$name.txt"
  end=$(date +%s)
  echo "$start $end" > "$OUT/$name.tempi"

  kill "$MON" 2>/dev/null || true
  wait "$MON" 2>/dev/null || true
  MON=""
  sleep "$PAUSE"
  stop_monitors
}

for rep in $(seq "$REPS"); do
  for cfg in fisse2 fisse6 hpa; do
    mac "kubectl delete hpa --all -n scc"
    case $cfg in
      fisse6) mac "kubectl scale deploy prediction -n scc --replicas=6" ;;
      *)      mac "kubectl scale deploy prediction -n scc --replicas=2" ;;
    esac
    if [[ $cfg == hpa ]]; then
      wait_replicas 2
      mac_apply < "$HPA_FILE"
      sleep 30   # tempo perché l'HPA legga le prime metriche
    fi
    for c in 50 200; do run_level "$cfg" "$c" "$rep"; done
  done
done

python3 - "$OUT" <<'PY' | tee "$OUT/riepilogo.txt"
import glob, os, re, sys
out = sys.argv[1]
print("configurazione conn rip   req/s    p99       errori%  repliche max  1o aumento(s)  al max(s)  ritorno a 2(s)  pronte al max(s)")
for f in sorted(glob.glob(os.path.join(out, "C_*_r*.txt"))):
    base = f[:-4]
    cfg, c, rep = re.search(r"C_(\w+?)_c(\d+)_r(\d+)", f).groups()
    t = open(f).read()
    tot = int(re.search(r"(\d+) requests in", t).group(1))
    rps = float(re.search(r"Requests/sec:\s+([\d.]+)", t).group(1))
    p99 = re.search(r"^\s+99%\s+(\S+)", t, re.M).group(1)
    err = sum(map(int, re.findall(r"Non-2xx or 3xx responses: (\d+)", t)))
    s = re.search(r"Socket errors: connect (\d+), read (\d+), write (\d+), timeout (\d+)", t)
    err += sum(map(int, s.groups())) if s else 0
    start, end = map(int, open(base + ".tempi").read().split())
    log = [(int(a), int(b)) for a, b in re.findall(r"^(\d+) (\d+)", open(base + ".repliche.log").read(), re.M)]
    load = [x for x in log if start <= x[0] <= end]
    ready = [(int(a), int(b)) for a, b in re.findall(r"^(\d+) \d+ (\d+)", open(base + ".repliche.log").read(), re.M)]
    top = max((n for _, n in load), default=0)
    first = full = back = full_ready = "-"
    if cfg == "hpa" and top > 2:
        first = next(a - start for a, n in load if n > 2)
        full = next(a - start for a, n in load if n == top)
        full_ready = next((a - start for a, n in ready if start <= a <= end and n == top), "non raggiunte")
        back = next((a - end for a, n in log if a > end and n == 2), "oltre pausa")
    print(f"{cfg:14} {c:>4} {rep:>3} {rps:8.1f}  {p99:8} {100*err/max(tot,1):7.2f}  {top:12}  {first!s:>13}  {full!s:>9}  {back!s:>14}  {full_ready!s:>16}")

print("\nPicco CPU per pod (m)")
for f in sorted(glob.glob(os.path.join(out, "C_*.top.log"))):
    peak = {}
    for pod, m in re.findall(r"^(\S+-\S+)\s+(\d+)m\s+\d+Mi\s*$", open(f).read(), re.M):
        peak[pod] = max(peak.get(pod, 0), int(m))
    top = sorted(peak.items(), key=lambda x: -x[1])[:8]
    print(os.path.basename(f)[:-8] + ": " + ", ".join(f"{p}={m}" for p, m in top))
PY
echo "Risultati in $OUT/"
