import json
import math
import os
import re
import selectors
import shutil
import stat
import subprocess
import time
import uuid

IMAGE = "python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7"
MAX_INPUT = 256 * 1024
MAX_OUTPUT = 64 * 1024
RUNNER = r"""
import json, sys
spec = json.load(sys.stdin)
ns = {}
exec(spec["code"], ns)
fn = ns[spec["function_name"]]
out = []
for args in spec["inputs"]:
    try:
        out.append({"actual": fn(*args)})
    except Exception as e:
        out.append({"error": "%s: %s" % (type(e).__name__, e)})
print(json.dumps(out, allow_nan=False))
"""


SANDBOX_INFRASTRUCTURE_ERRORS = (
    "Docker CLI not found", "Local Docker socket not found", "Cannot access local Docker socket",
    "Could not create sandbox", "Docker sandbox setup timed out", "Docker sandbox error", "Sandbox cleanup",
)


class SandboxError(Exception):
    pass


def extract_code(text):
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    if blocks:
        return max(blocks, key=len)
    return text


def _docker_command():
    docker = shutil.which("docker")
    if not docker:
        candidate = os.path.expanduser("~/.docker/bin/docker")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            docker = candidate
    if not docker:
        raise SandboxError("Docker CLI not found; code execution is disabled")
    for path in (os.path.expanduser("~/.docker/run/docker.sock"), "/var/run/docker.sock"):
        try:
            if stat.S_ISSOCK(os.stat(path).st_mode):
                return [docker, "--host", "unix://" + path]
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise SandboxError("Cannot access local Docker socket %s: %s" % (path, exc))
    raise SandboxError("Local Docker socket not found; code execution is disabled")


def _environment():
    env = os.environ.copy()
    for name in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
        env.pop(name, None)
    return env


def _run_attached(command, payload, timeout, env):
    proc = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env
    )
    selector = selectors.DefaultSelector()
    output = {"stdout": bytearray(), "stderr": bytearray()}
    deadline = time.monotonic() + timeout
    try:
        for stream, event, name in (
            (proc.stdin, selectors.EVENT_WRITE, "stdin"),
            (proc.stdout, selectors.EVENT_READ, "stdout"),
            (proc.stderr, selectors.EVENT_READ, "stderr"),
        ):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, event, name)
        remaining = memoryview(payload)
        while selector.get_map():
            wait = deadline - time.monotonic()
            if wait <= 0:
                raise SandboxError("Timed out after %ss" % timeout)
            for key, _ in selector.select(wait):
                if key.data == "stdin":
                    try:
                        written = os.write(key.fileobj.fileno(), remaining)
                    except BrokenPipeError:
                        written = 0
                        remaining = remaining[:0]
                    remaining = remaining[written:]
                    if not remaining:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                else:
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                        continue
                    output[key.data].extend(chunk)
                    if sum(len(value) for value in output.values()) > MAX_OUTPUT:
                        raise SandboxError("Sandbox output limit exceeded")
        wait = deadline - time.monotonic()
        if wait <= 0:
            raise SandboxError("Timed out after %ss" % timeout)
        try:
            status = proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            raise SandboxError("Timed out after %ss" % timeout)
        return status, bytes(output["stdout"]), bytes(output["stderr"])
    finally:
        selector.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream and not stream.closed:
                stream.close()


def _remove_sandbox(docker, name, env):
    try:
        removed = subprocess.run(
            docker + ["rm", "--force", name], capture_output=True, text=True, timeout=30, env=env
        )
        if removed.returncode == 0 or "no such container" in removed.stderr.lower():
            return
        if "removal of container" not in removed.stderr or "already in progress" not in removed.stderr:
            raise SandboxError("Sandbox cleanup failed for %s: %s" % (name, removed.stderr.strip()[:500]))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            inspected = subprocess.run(
                docker + ["inspect", "--format", "{{.State.Status}}", name],
                capture_output=True, text=True, timeout=5, env=env,
            )
            if inspected.returncode:
                if "no such object" in inspected.stderr.lower() or "no such container" in inspected.stderr.lower():
                    return
                raise SandboxError("Sandbox cleanup check failed for %s: %s" % (name, inspected.stderr.strip()[:500]))
            time.sleep(0.1)
        raise SandboxError("Sandbox cleanup did not finish for %s" % name)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SandboxError("Sandbox cleanup failed for %s: %s" % (name, exc))


def _execute(payload, timeout):
    docker = _docker_command()
    env = _environment()
    name = "cliosight-code-" + uuid.uuid4().hex
    create = docker + [
        "create", "--name", name, "--interactive", "--rm", "--pull=never",
        "--network=none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--pids-limit=32",
        "--memory=128m", "--memory-swap=128m", "--cpus=0.5",
        "--user=65534:65534", "--ulimit=nofile=64:64", "--ulimit=core=0:0",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m", "--workdir=/tmp",
        "--log-driver=none", IMAGE, "timeout", "--signal=KILL",
        "%ss" % (math.ceil(timeout) + 1), "python", "-I", "-c", RUNNER,
    ]
    try:
        created = subprocess.run(create, capture_output=True, text=True, timeout=30, env=env)
        if created.returncode:
            raise SandboxError("Could not create sandbox: " + created.stderr.strip()[:500])
        status, stdout, stderr = _run_attached(
            docker + ["start", "--attach", "--interactive", name], payload, timeout, env
        )
        if status:
            raise SandboxError("Code did not run: " + stderr.decode("utf-8", "replace").strip()[:500])
        return stdout
    except subprocess.TimeoutExpired:
        raise SandboxError("Docker sandbox setup timed out")
    except OSError as exc:
        raise SandboxError("Docker sandbox error: %s" % exc)
    finally:
        _remove_sandbox(docker, name, env)


def _reject_constant(value):
    raise ValueError("Invalid JSON constant: " + value)


def verify(response, function_name, tests, timeout=10, require_int=False):
    try:
        if type(require_int) is not bool:
            raise SandboxError("require_int must be a boolean")
        if not isinstance(function_name, str) or not function_name.isidentifier():
            raise SandboxError("Invalid function name")
        if not tests or not all(
            isinstance(t, dict) and isinstance(t.get("args"), list)
            and (("expected" in t) != ("expected_error" in t))
            and ("expected_error" not in t or (
                isinstance(t["expected_error"], str) and t["expected_error"].isidentifier()
            ))
            for t in tests
        ):
            raise SandboxError("Tests must contain arguments and exactly one expected value or exception name")
        if not isinstance(timeout, (int, float)) or not 0 < timeout <= 60:
            raise SandboxError("Timeout must be between 0 and 60 seconds")
        spec = {
            "code": extract_code(response),
            "function_name": function_name,
            "inputs": [test["args"] for test in tests],
        }
        payload = json.dumps(spec, allow_nan=False).encode("utf-8")
        if len(payload) > MAX_INPUT:
            raise SandboxError("Sandbox input limit exceeded")
        raw = _execute(payload, timeout)
        results = json.loads(raw, parse_constant=_reject_constant)
        if not isinstance(results, list) or len(results) != len(tests):
            raise SandboxError("Invalid sandbox result count")
        if any(not isinstance(result, dict) or set(result) not in ({"actual"}, {"error"}) for result in results):
            raise SandboxError("Invalid sandbox result format")
        if any("error" in result and not isinstance(result["error"], str) for result in results):
            raise SandboxError("Invalid sandbox error format")
    except (SandboxError, TypeError, ValueError, UnicodeDecodeError, RecursionError) as exc:
        return {"pass": False, "detail": str(exc), "failed_tests": []}
    failed = []
    for test, result in zip(tests, results):
        actual = result.get("error", result.get("actual"))
        if "expected_error" in test:
            passed = "error" in result and result["error"].partition(":")[0] == test["expected_error"]
            expected = test["expected_error"]
        else:
            passed = "error" not in result and actual == test["expected"] and (not require_int or type(actual) is int)
            expected = test["expected"]
        if not passed:
            failed.append({"args": test["args"], "expected": expected, "actual": actual})
    return {
        "pass": not failed,
        "detail": "%d/%d tests passed" % (len(tests) - len(failed), len(tests)),
        "failed_tests": failed,
    }
