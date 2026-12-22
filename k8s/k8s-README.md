# Kubernetes deployment (WP4)

How to start the whole application on the local Kubernetes cluster of Docker Desktop, from an empty cluster to a working `https://localhost`. Run every command from the project root.

## What gets deployed

All application resources live in the namespace `scc`.

| File | What it creates |
|---|---|
| `00-namespace.yaml` | Namespace `scc` |
| `01-configmap.yaml` | Public addresses of the services (`scc-config`) |
| `02-db.yaml` | PostgreSQL 18.7: StatefulSet `db` with `db-0` (primary) and `db-1` (synchronous standby), 1Gi volume each |
| `db-primary.yaml` | Service `db-primary`, always pointing to `db-0`: the services write only there |
| `07-db-setup.yaml` | Job `db-setup`: creates tables, registers model v1, creates one database user per service with only the permissions it needs |
| `03-auth.yaml`, `03-panels.yaml`, `03-prediction.yaml` | Deployments and Services of the three services, 2 replicas each |
| `04-nginx.yaml` | NGINX, the only entry point: TLS, routing by path, Service of type LoadBalancer on ports 80 and 443 |
| `hpa-prediction.yaml` | HorizontalPodAutoscaler: prediction from 2 to 6 replicas at 70% CPU |
| `05-networkpolicy.yaml` | Default-deny on ingress plus the allowed paths (NGINX → services, panels → prediction, services → db) |
| `06-pdb.yaml` | PodDisruptionBudgets: at least 1 replica of each service stays up during maintenance |

Secrets are not in the repository: they are created from `.env` and from a local certificate.

## Requirements

- **Docker Desktop** with Kubernetes enabled in **kind** mode, **3 nodes** (Settings → Kubernetes). The nodes are `desktop-control-plane`, `desktop-worker`, `desktop-worker2`.
- **Resources assigned to Docker Desktop** (Settings → Resources): at least **10 GB of memory**. The three kind nodes share the same virtual machine. With about 4 GB the cluster runs close to its memory limit and the network policies need about 2 minutes to cover a new Pod, which causes errors at every rolling update.
- `kubectl`, `openssl`.
- A `.env` file in the project root, copied from `env.template`, with every value filled in. Generate each password with `openssl rand -hex 24`:

  | Key | Used by |
  |---|---|
  | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | database owner (only the db and the `db-setup` Job) |
  | `REPLICATION_PASSWORD` | replication from `db-0` to `db-1` |
  | `SCC_AUTH_PASSWORD`, `SCC_PANELS_PASSWORD`, `SCC_PREDICTION_PASSWORD` | the database user of each service |
  | `SECRET_KEY` | signs the access tokens, shared by all services |

  `.env` is never committed.

## Start from an empty cluster

### 1. Context and namespace

```bash
kubectl config use-context docker-desktop
kubectl get nodes
kubectl apply -f k8s/00-namespace.yaml
```

`kubectl get nodes` must list the three nodes as `Ready`.

### 2. Secrets

```bash
kubectl create secret generic scc-secrets -n scc --from-env-file=.env

openssl req -x509 -nodes -newkey rsa:2048 -days 365 \
  -subj "/CN=localhost" -addext "subjectAltName=DNS:localhost" \
  -keyout tls.key -out tls.crt
kubectl create secret tls nginx-tls -n scc --cert=tls.crt --key=tls.key
```

The certificate is self-signed: the browser shows a warning the first time. `tls.key` and `tls.crt` are ignored by git.

### 3. Images

The cluster does not download the application images (`imagePullPolicy: Never`): they are built locally and imported into every node.

```bash
for s in auth panels prediction; do
  docker build -f docker/$s.Dockerfile -t scc-$s:1.3 .
done
docker build -f docker/nginx.Dockerfile -t scc-nginx:1.0 .

for n in desktop-control-plane desktop-worker desktop-worker2; do
  for i in scc-auth:1.3 scc-panels:1.3 scc-prediction:1.3 scc-nginx:1.0; do
    docker save $i | docker exec -i $n ctr -n k8s.io images import -
  done
done
```

Check: `docker exec desktop-worker ctr -n k8s.io images ls | grep scc-` lists the four images.

### 4. Database

```bash
kubectl apply -n scc -f k8s/01-configmap.yaml -f k8s/02-db.yaml -f k8s/db-primary.yaml
kubectl rollout status -n scc statefulset/db --timeout=300s
kubectl exec -n scc db-0 -- psql -U scc -c "SELECT application_name, state, sync_state FROM pg_stat_replication"
```

The last command must show `standby | streaming | sync`.

### 5. Tables and database users

```bash
kubectl apply -n scc -f k8s/07-db-setup.yaml
kubectl wait -n scc --for=condition=complete job/db-setup --timeout=180s
kubectl logs -n scc job/db-setup -c grants
```

The log ends with `utenti e permessi pronti`. The Job can be run again without harm, also when the network policies are active (they let Pods labelled `app: db-setup` reach the db): `kubectl delete job db-setup -n scc`, then apply again.

### 6. Services, NGINX, autoscaling, policies

```bash
kubectl apply -n scc -f k8s/03-auth.yaml -f k8s/03-panels.yaml -f k8s/03-prediction.yaml -f k8s/04-nginx.yaml

kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl patch deployment metrics-server -n kube-system --type=json \
  -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'

kubectl apply -n scc -f k8s/hpa-prediction.yaml -f k8s/05-networkpolicy.yaml -f k8s/06-pdb.yaml
kubectl get pods -n scc -o wide
```

metrics-server needs `--kubelet-insecure-tls` because the kubelets of Docker Desktop use self-signed certificates. Wait until every Pod is `1/1 Running`.

### 7. First users and training data

```bash
kubectl exec -it -n scc deploy/auth -- python -m flask --app auth.app:create_app create-user neurologist neuro1
kubectl exec -it -n scc deploy/auth -- python -m flask --app auth.app:create_app create-user admin admin1

POD=$(kubectl get pod -n scc -l app=panels -o jsonpath='{.items[0].metadata.name}')
kubectl cp model/dev_set.csv scc/$POD:/tmp/dev_set.csv
kubectl exec -n scc $POD -- python -m flask --app panels.app:create_app load-training /tmp/dev_set.csv
```

The password is asked twice (at least 8 characters). The training data are needed for retraining.

### 8. Open the app

Once every Pod is `1/1 Running`, the app is at **<https://localhost>**, in any browser on the same Mac. It opens on the login page.

- The first time, the browser warns that the certificate is not trusted, because it is self-signed. Accept it to continue: in Chrome "Advanced" → "Proceed to localhost"; in Safari "Show Details" → "visit this website"; in Firefox "Advanced" → "Accept the Risk and Continue".
- Log in with the accounts of step 7: `neuro1` (doctor) or `admin1` (administrator). Patients are registered by the doctor from their panel and log in on the same page.
- `http://localhost` redirects to HTTPS. The services have no other address reachable from the Mac: everything goes through NGINX.

If the page does not answer, check that the Pods are running (`kubectl get pods -n scc`) and that the Compose stack of WP3 is stopped (`docker compose down`), since it uses the same ports 80 and 443.

### 9. Check

Quick checks from the terminal:

```bash
curl -sk -o /dev/null -w "%{http_code}\n" https://localhost/login        # 200
curl -s  -o /dev/null -w "%{http_code}\n" http://localhost/login         # 301 to HTTPS
kubectl get hpa -n scc                                                    # cpu: x%/70%
kubectl get networkpolicy -n scc                                          # 6 policies
```

## Everyday use

| Task | Command |
|---|---|
| State of the Pods | `kubectl get pods -n scc -o wide` |
| Logs of a service | `kubectl logs -n scc deploy/panels --tail=50` |
| CPU and memory | `kubectl top pods -n scc` |
| Deploy a new image | build and import it (step 3) with a new tag, change the tag in the manifest, `kubectl apply`, then `kubectl rollout status -n scc deploy/<name>` |
| Roll back | `kubectl rollout undo -n scc deploy/<name>` |
| Spread replicas again after a drain | `kubectl rollout restart -n scc deploy/<name>` |
| Change a password in `.env` | `kubectl create secret generic scc-secrets -n scc --from-env-file=.env --dry-run=client -o yaml \| kubectl apply -f -`, then run the `db-setup` Job again and restart the services |
| Backup of the database | `kubectl exec -n scc db-0 -- pg_dump -U scc -d scc > backup.sql` (keep it out of git) |

## If something does not start

| Symptom | Likely cause |
|---|---|
| `ErrImageNeverPull` | the image is not in the node: repeat the import of step 3 |
| A service is not Ready, log says `password authentication failed` | the Secret lacks a key, or the `db-setup` Job ran before the Secret was updated: fix `.env`, recreate the Secret, run the Job again |
| A service is not Ready, log says `permission denied` | a permission is missing in `07-db-setup.yaml` |
| `db-1` not created or stuck in `Init` | `db-0` is not ready yet, or `REPLICATION_PASSWORD` is missing |
| HPA shows `<unknown>/70%` | metrics-server not ready yet, or the patch of step 6 is missing |
| `https://localhost` does not answer | port 80 or 443 already in use on the Mac (for example by the Compose stack of WP3: `docker compose down`) |

## Remove everything

```bash
kubectl delete namespace scc
```

This also deletes the database volumes. metrics-server stays in `kube-system`.
