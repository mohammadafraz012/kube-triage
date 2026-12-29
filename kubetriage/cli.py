"""Collect Kubernetes resource metadata and rank common failure signals."""

import argparse
import json
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class Finding:
    severity: str
    resource: str
    reason: str
    detail: str
    next_step: str


RANK = {"critical": 0, "warning": 1, "info": 2}
WAITING = {
    "CrashLoopBackOff": ("critical", "Inspect previous container logs and recent application changes."),
    "ImagePullBackOff": ("critical", "Check image tag, registry access, and image pull credentials."),
    "ErrImagePull": ("critical", "Check image tag, registry availability, and image pull credentials."),
    "CreateContainerConfigError": ("critical", "Inspect referenced configuration and Secret existence."),
    "CreateContainerError": ("critical", "Inspect pod events and container runtime configuration."),
}


def collect(namespace, context, kind, timeout):
    cmd = ["kubectl"]
    if context:
        cmd += ["--context", context]
    cmd += ["--namespace", namespace, "get", kind, "-o", "json",
            f"--request-timeout={timeout}s"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                timeout=timeout + 5, check=True)
        data = json.loads(result.stdout)
        if not isinstance(data.get("items"), list):
            raise ValueError("Expected Kubernetes List response")
        return data["items"]
    except FileNotFoundError:
        raise RuntimeError("kubectl not found; install it or use --snapshot") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Timed out collecting {kind}") from None
    except subprocess.CalledProcessError:
        raise RuntimeError(f"Could not read {kind}; check context, connectivity and RBAC") from None


def analyze(snapshot, restart_threshold=5):
    findings = []

    def add(severity, resource, reason, detail, next_step):
        findings.append(Finding(severity, resource, reason, detail, next_step))

    for pod in snapshot.get("pods", []):
        meta, status = (pod.get(k) or {} for k in ("metadata", "status"))
        name = f"pod/{meta.get('name', 'unknown')}"
        if meta.get("deletionTimestamp") or status.get("phase") == "Succeeded":
            continue
        conditions = status.get("conditions") or []
        for cond in conditions:
            if cond.get("type") == "PodScheduled" and cond.get("status") == "False":
                add("critical", name, "Unschedulable", "Pod is not scheduled.",
                    "Inspect scheduling events, capacity, taints, affinity, and PVC binding.")
        if status.get("phase") == "Failed":
            add("critical", name, "PodFailed", "Pod phase is Failed.",
                "Inspect pod status and controller events.")
        for cs in (status.get("initContainerStatuses") or []) + (status.get("containerStatuses") or []):
            cname = cs.get("name", "unknown")
            resource = f"{name}:{cname}"
            state = cs.get("state") or {}
            reason = (state.get("waiting") or {}).get("reason")
            if reason in WAITING:
                severity, step = WAITING[reason]
                add(severity, resource, reason, "Container is waiting.", step)
            current = (state.get("terminated") or {}).get("reason")
            last = ((cs.get("lastState") or {}).get("terminated") or {}).get("reason")
            if current == "OOMKilled" or last == "OOMKilled":
                add("critical" if current == "OOMKilled" else "warning", resource,
                    "OOMKilled", "Current or previous termination was caused by memory exhaustion.",
                    "Compare memory usage with limits; investigate application memory growth.")
            restarts = cs.get("restartCount", 0)
            if restarts >= restart_threshold:
                add("warning", resource, "HighRestarts", f"{restarts} cumulative restarts.",
                    "Compare restart count over time and inspect previous logs.")
        if status.get("phase") == "Running" and any(
            c.get("type") == "Ready" and c.get("status") == "False" for c in conditions
        ):
            add("warning", name, "NotReady", "Running pod is not Ready.",
                "Check readiness probes, sidecars, dependencies and endpoints.")

    for deployment in snapshot.get("deployments", []):
        name = f"deployment/{deployment.get('metadata', {}).get('name', 'unknown')}"
        desired = deployment.get("spec", {}).get("replicas", 1)
        status = deployment.get("status") or {}
        available = status.get("availableReplicas", 0)
        if desired > 0 and available < desired:
            add("critical" if available == 0 else "warning", name, "UnavailableReplicas",
                f"{available}/{desired} desired replicas available.",
                "Check rollout status, ReplicaSets, pod failures and capacity.")
        for condition in status.get("conditions") or []:
            if condition.get("reason") == "ProgressDeadlineExceeded" and condition.get("status") == "False":
                add("critical", name, "ProgressDeadlineExceeded", "Rollout exceeded its progress deadline.",
                    "Inspect rollout status and recent deployment changes; assess rollback manually.")

    # Events are evidence of past observations, not proof of an ongoing failure.
    seen = set()
    for event in snapshot.get("events", []):
        if event.get("type") != "Warning":
            continue
        ref = event.get("involvedObject") or event.get("regarding") or {}
        resource = f"{ref.get('kind', 'resource').lower()}/{ref.get('name', 'unknown')}"
        reason = event.get("reason", "Unknown")
        key = (resource, reason)
        if key in seen:
            continue
        seen.add(key)
        add("info", resource, f"Event:{reason}", "Warning event observed; may be historical.",
            "Check event timestamp and details in the cluster.")
    return sorted(findings, key=lambda f: (RANK[f.severity], f.resource, f.reason))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--namespace", help="Namespace to inspect (live mode)")
    mode.add_argument("--snapshot", type=Path, help="Analyze an offline JSON snapshot")
    parser.add_argument("--context", help="Required explicit kubeconfig context in live mode")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    parser.add_argument("--timeout", type=int, default=15)
    parser.add_argument("--restart-threshold", type=int, default=5)
    parser.add_argument("--fail-on", choices=["critical", "warning", "never"], default="never")
    args = parser.parse_args(argv)
    if args.namespace and not args.context:
        parser.error("--context is required with --namespace")
    if args.snapshot and args.context:
        parser.error("--context is only supported in live mode")
    if args.timeout < 1 or args.restart_threshold < 1:
        parser.error("Timeout and restart threshold must be positive")
    try:
        if args.snapshot:
            snapshot = json.loads(args.snapshot.read_text())
            if not isinstance(snapshot, dict) or any(
                key not in snapshot or not isinstance(snapshot[key], list)
                for key in ("pods", "deployments", "events")
            ):
                raise ValueError("Snapshot must contain pods, deployments and events arrays")
        else:
            snapshot = {k: collect(args.namespace, args.context, k, args.timeout)
                        for k in ("pods", "deployments", "events")}
        findings = analyze(snapshot, args.restart_threshold)
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError) as exc:
        print(f"Collection or input error: {exc}", file=sys.stderr)
        return 2
    if args.format == "json":
        print(json.dumps({"findings": [asdict(f) for f in findings]}, indent=2))
    else:
        if not findings:
            print("No matching failure signals found. This does not prove cluster health.")
        for f in findings:
            print(f"[{f.severity.upper()}] {f.resource} - {f.reason}: {f.detail}")
            print(f"  Next: {f.next_step}")
    if args.fail_on != "never" and any(RANK[f.severity] <= RANK[args.fail_on] for f in findings):
        return 1
    return 0
