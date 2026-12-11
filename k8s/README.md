# k8s — k3s multi-node orchestration (phase 4)

Running the whole pipeline on a k3s cluster — **4 nodes** (the proposal's "desired" setup):

| Node | Role | What runs there |
|--------|------|-----------|
| **atlas** (8GB, always-on) | k3s server (control plane) + storage | postgres, kafka |
| **forge** (32GB) | k3s agent + compute | collector, ingest, api, spark-master, spark-worker |
| **laptop-1/2** (8GB, Linux VM) | k3s agent | spark-worker (only) |

Placement is by nodeSelector: stateful (postgres/kafka) -> atlas; application and the Spark
master -> forge; Spark workers -> a DaemonSet on every `ttc/spark=true` node
(forge + 2 laptops = 3 workers).

> **Spark workers on laptops** = the feature job really is distributed across 3 workers —
> that is the "distributed Big Data" demonstration. Outside the demo the laptops should be off.

---

## 1. k3s server (atlas)
```bash
curl -sfL https://get.k3s.io | sh -          # on atlas
sudo cat /var/lib/rancher/k3s/server/node-token   # <- the TOKEN for the agents
ip -4 addr                                    # <- atlas's IP (ATLAS_IP)
```

## 2. Joining the agents (forge, laptop-1, laptop-2 — on each Linux box)
```bash
curl -sfL https://get.k3s.io | K3S_URL=https://<ATLAS_IP>:6443 K3S_TOKEN=<TOKEN> sh -
```
> The laptops need Linux (the k3s agent is Linux-only) — per CLAUDE.md's plan, a small Linux
> VM on each.

Check (from atlas): `sudo k3s kubectl get nodes` — 4 Ready nodes should appear.
Below, `kubectl` = `sudo k3s kubectl` (or copy `/etc/rancher/k3s/k3s.yaml` to `~/.kube/config`).

## 3. Labelling the nodes
```bash
kubectl label node <atlas>    ttc/storage=true
kubectl label node <forge>    ttc/role=compute ttc/spark=true
kubectl label node <laptop-1> ttc/spark=true
kubectl label node <laptop-2> ttc/spark=true
```

## 4. Building the images and distributing them to the nodes
k3s uses containerd, not docker, so local images have to reach each node's containerd.
**Recommended — a small registry** (on forge, which has Docker and the repo):

```bash
# on forge (repo root):
docker compose build collector api ingest                    # ttc-* images
docker compose --profile spark build spark-master            # ttc-spark
docker run -d -p 5000:5000 --name registry --restart=always registry:2
for img in ttc-collector ttc-ingest ttc-api ttc-spark; do
  # compose builds the images under different names — retag and push:
  docker tag $(docker compose images -q ${img#ttc-} 2>/dev/null || echo $img) <FORGE_IP>:5000/$img:latest
  docker push <FORGE_IP>:5000/$img:latest
done
```
Then on each node add the insecure registry `<FORGE_IP>:5000` to
`/etc/rancher/k3s/registries.yaml`, point the manifests' images at
`<FORGE_IP>:5000/ttc-*:latest` (with sed or kustomize), and restart k3s.

**Alternative (no registry, per node):**
```bash
docker save ttc-spark:latest | ssh <node> 'sudo k3s ctr images import -'
```
(ttc-collector/ingest/api -> forge only; ttc-spark -> forge + both laptops.)

## 5. The secret (API_KEY) — never committed
```bash
kubectl create namespace ttc 2>/dev/null
kubectl -n ttc create secret generic ttc-secret \
  --from-literal=API_KEY=<the-real-X-Api-Key> \
  --from-literal=POSTGRES_PASSWORD=ttc
```

## 6. WARNING — stop atlas's systemd collector (to avoid a double poll)
```bash
sudo systemctl stop ttc-collector     # on atlas — otherwise the TTC API gets polled twice
```

## 7. apply
```bash
kubectl apply -f 00-namespace.yaml -f 10-postgres.yaml -f 20-kafka.yaml \
              -f 30-app.yaml -f 40-spark.yaml
kubectl -n ttc get pods -o wide          # see what landed on which node
```
Check: the Spark master UI at `http://<node-ip>:30808` -> **3 Alive Workers**.
The API: `curl http://<node-ip>:30500/health`.

## 8. The distributed feature job
```bash
kubectl -n ttc create -f 50-spark-features-job.yaml
kubectl -n ttc logs job/spark-features -f     # "training rows: N" + the Postgres table training_row
```
In the Spark UI you will see tasks spread across all three workers — that is the 4-node
distributed run.

## Known delicate points (to verify on a live cluster)
- **Spark standalone DNS** on k8s: if a worker fails to register with the master, see
  `SPARK_MASTER_HOST` / the headless svc (40-spark.yaml). The master UI (30808) should show
  3 workers.
- **client-mode driver.host**: 50-...job.yaml sets `spark.driver.host=$(POD_IP)`, which is
  needed for the executors to find the driver.
- **PVC**: k3s's default local-path provisioner pins a pod to its node (RWO). postgres/kafka
  stay on atlas (ttc/storage=true), and so does their data.
- The manifests are written and reviewed statically; a live 4-node apply is a step for your
  own hardware.
