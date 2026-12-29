import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch, Mock

from kubetriage.cli import analyze, collect, main


def snapshot(pods=(), deployments=(), events=()):
    return {"pods": list(pods), "deployments": list(deployments), "events": list(events)}


class TriageTests(unittest.TestCase):
    def test_healthy(self):
        self.assertEqual(analyze(snapshot()), [])

    def test_crash_and_oom_and_restarts(self):
        pod = {"metadata": {"name": "api"}, "status": {"phase": "Running",
               "containerStatuses": [{"name": "app", "restartCount": 7,
               "state": {"waiting": {"reason": "CrashLoopBackOff"}},
               "lastState": {"terminated": {"reason": "OOMKilled"}}}]}}
        result = analyze(snapshot(pods=[pod]))
        self.assertEqual([x.reason for x in result], ["CrashLoopBackOff", "HighRestarts", "OOMKilled"])

    def test_zero_replicas_not_failure(self):
        self.assertEqual(analyze(snapshot(deployments=[{"spec": {"replicas": 0}}])), [])

    def test_unavailable_replicas(self):
        dep = {"metadata": {"name": "api"}, "spec": {"replicas": 3}, "status": {"availableReplicas": 1}}
        finding = analyze(snapshot(deployments=[dep]))[0]
        self.assertEqual(finding.severity, "warning")
        self.assertIn("1/3", finding.detail)

    def test_unscheduled(self):
        pod = {"status": {"conditions": [{"type": "PodScheduled", "status": "False"}]}}
        self.assertEqual(analyze(snapshot(pods=[pod]))[0].reason, "Unschedulable")

    def test_init_container(self):
        pod = {"status": {"initContainerStatuses": [{"name": "init", "state": {"waiting": {"reason": "ErrImagePull"}}}]}}
        self.assertEqual(analyze(snapshot(pods=[pod]))[0].reason, "ErrImagePull")

    def test_completed_pod_skipped(self):
        pod = {"status": {"phase": "Succeeded", "containerStatuses": [{"restartCount": 10}]}}
        self.assertEqual(analyze(snapshot(pods=[pod])), [])

    def test_events_deduplicated_as_info(self):
        e = {"type": "Warning", "reason": "FailedScheduling", "involvedObject": {"kind": "Pod", "name": "api"}}
        findings = analyze(snapshot(events=[e,e]))
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].severity, "info")

    @patch("kubetriage.cli.subprocess.run")
    def test_collection_explicit_context(self, run):
        run.return_value = Mock(stdout='{"items": []}')
        self.assertEqual(collect("staging", "test", "pods", 15), [])
        self.assertEqual(run.call_args.args[0][:5], ["kubectl", "--context", "test", "--namespace", "staging"])

    def test_cli_json_and_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot.json"
            path.write_text(json.dumps(snapshot(deployments=[{"spec": {"replicas": 1}}])))
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["--snapshot", str(path), "--format", "json", "--fail-on", "critical"]), 1)
            self.assertEqual(json.loads(out.getvalue())["findings"][0]["severity"], "critical")

    def test_invalid_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid.json"
            path.write_text("{}")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--snapshot", str(path)]), 2)


if __name__ == "__main__":
    unittest.main()
