# Kube-Triage

[![CI](https://github.com/mohammadafraz012/kube-triage/actions/workflows/ci.yml/badge.svg)](https://github.com/mohammadafraz012/kube-triage/actions/workflows/ci.yml)

**Kubernetes incident diagnostics · Read-only automation · Python**

A read-only CLI for first-response Kubernetes incident triage. It turns resource
metadata into a prioritized list of failure signals and suggested investigation steps.

During an on-call incident, quickly distinguish an application crash from a
failed rollout, an image-pull problem, or scheduling pressure without running
a dozen individual commands.

## Example investigation

The bundled snapshot reproduces a checkout workload with a crash loop, prior
OOM termination, unavailable deployment replicas and a scheduling failure.
The tool prioritizes the signals rather than claiming a definitive root cause.

```text
[CRITICAL] pod/checkout-api-7d8c:api - CrashLoopBackOff: Container is waiting.
  Next: Inspect previous container logs and recent application changes.
[CRITICAL] pod/worker-5ca - Unschedulable: Pod is not scheduled.
  Next: Inspect scheduling events, capacity, taints, affinity, and PVC binding.
[WARNING] deployment/checkout-api - UnavailableReplicas: 1/3 desired replicas available.
  Next: Check rollout status, ReplicaSets, pod failures and capacity.
```

## Quick start

Requires Python 3.11+ (no third-party Python dependencies). Live mode also
requires kubectl and an existing authenticated kubeconfig.

```bash
git clone https://github.com/mohammadafraz012/kube-triage.git
cd kube-triage
python3 -m kubetriage --snapshot examples/incident.json
```

Run against a cluster (explicit context is mandatory):

```bash
kubectl config get-contexts
python3 -m kubetriage --context my-cluster --namespace staging
```

Machine-readable output and CI failure thresholds:

```bash
python3 -m kubetriage --snapshot examples/incident.json --format json --fail-on critical
```

Exit codes: 0 for successful diagnostic execution without a matching configured
threshold, 1 for findings matching the threshold, 2 for invalid input or
collection failure.

## Detection rules

| Signal | Severity | Investigation |
|---|---|---|
| CrashLoopBackOff | Critical | Previous logs, recent deployment |
| ImagePullBackOff / ErrImagePull | Critical | Image tag and registry access |
| Container configuration error | Critical | Referenced ConfigMaps, Secrets |
| Unschedulable pod | Critical | Nodes, taints, affinity, PVCs |
| OOMKilled | Critical/current; warning/previous | Resource limits and memory trends |
| Unavailable replicas | Critical/none; warning/partial | Rollout status, pods, capacity |
| Rollout deadline exceeded | Critical | Deployment events, recent changes |
| High cumulative restarts | Warning | Restart rate and previous logs |
| Running but not ready | Warning | Probes, sidecars and dependencies |
| Kubernetes warning event | Info | Verify event timestamp and relevance |

## Design

```mermaid
flowchart LR
    A[Explicit kubectl context] --> C[Collect resource lists]
    B[Offline JSON snapshot] --> D[Rule evaluator]
    C --> D
    D --> E[Prioritized findings]
    E --> F[Text report]
    E --> G[JSON report]
```

Collection and analysis are independent so rules can be tested offline. The
collector executes only Kubernetes GET operations; it does not read Secrets or
logs, change kubeconfig, restart workloads, or perform remediation. Use a
namespace-scoped Role granting list access to pods, deployments, and events.
An example is provided in `deploy/read-only-rbac.yaml`; bind it only to authorized
identities using your team's access process.

## Development

```bash
python3 -m unittest discover -s tests -v
```

GitHub Actions runs the suite on Python 3.11, 3.12 and 3.13.

## Operational limitations

The output is diagnostic evidence, not a root-cause determination. API reads
occur sequentially, so the results are not an atomic cluster snapshot.
Restart counts are cumulative; historical event warnings may no longer be
relevant. No detection rule matching does not prove service health. This tool
does not evaluate application SLOs, node metrics, network reachability, or
resource utilization. Validate suggested investigations before making changes.

## Related project

[SLO Control Plane](https://github.com/mohammadafraz012/slo-control-plane) complements
incident diagnosis with request-based availability objectives, Prometheus burn-rate
alerts and error-budget monitoring.
