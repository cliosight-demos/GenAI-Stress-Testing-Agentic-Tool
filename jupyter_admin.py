import json
import os
import signal
import socket
import subprocess
import time
from pathlib import Path

from jupyter_server.auth.security import passwd


class JupyterAdminError(RuntimeError):
    pass


MANAGED_PORT = 8889


def _config_path(home):
    return (Path(home) if home is not None else Path.home()) / ".jupyter" / "jupyter_server_config.json"


def _processes():
    output = subprocess.check_output(["ps", "-ax", "-o", "pid=,args="], text=True)
    return [(int(parts[0]), parts[1]) for line in output.splitlines()
            if len(parts := line.strip().split(" ", 1)) == 2]


def _is_managed_lab(pid, command, root):
    markers = ("-m managed_jupyter", f"--root {root}", f"--port {MANAGED_PORT}")
    return pid != os.getpid() and all(marker in command for marker in markers)


def _listening():
    try:
        with socket.create_connection(("127.0.0.1", MANAGED_PORT), timeout=0.25):
            return True
    except OSError:
        return False


def managed_process(root):
    """Return the verified managed server PID, or None when it is unavailable."""
    root = str(Path(root).resolve())
    try:
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{MANAGED_PORT}", "-sTCP:LISTEN", "-t"],
            capture_output=True, text=True, check=False,
        )
    except OSError as exc:
        raise JupyterAdminError("Could not check the managed Jupyter server.") from exc
    if result.returncode == 1 and not result.stdout:
        return None
    if result.returncode != 0:
        raise JupyterAdminError("Could not inspect the managed Jupyter listener.")
    try:
        listeners = {int(line) for line in result.stdout.splitlines()}
    except ValueError as exc:
        raise JupyterAdminError("Invalid managed Jupyter listener information.") from exc
    matches = [pid for pid, command in _processes()
               if pid in listeners and _is_managed_lab(pid, command, root)]
    return matches[0] if len(listeners) == len(matches) == 1 else None


def set_password_and_restart(password, root, home=None, executable=None):
    """Set the Lab password and restart only the verified managed Lab process."""
    root = str(Path(root).resolve())
    executable = executable or str(Path(root) / ".venv" / "bin" / "python")
    config_path = _config_path(home)
    pid = managed_process(root)
    if pid is None:
        raise JupyterAdminError("The managed JupyterLab server is not running.")
    old_config = config_path.read_bytes() if config_path.exists() else None
    config = json.loads(old_config) if old_config else {}
    config.setdefault("ServerApp", {})["password"] = passwd(password)
    config_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = config_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(config, indent=2) + "\n")
    temporary.chmod(0o600)
    os.replace(temporary, config_path)

    os.kill(pid, signal.SIGTERM)
    for _ in range(40):
        if not _listening():
            break
        time.sleep(0.25)
    else:
        if old_config is None:
            config_path.unlink(missing_ok=True)
        else:
            config_path.write_bytes(old_config)
        raise JupyterAdminError("JupyterLab did not stop; the password configuration was restored.")

    log_path = Path(root) / "jupyter-managed.log"
    with log_path.open("ab") as log:
        subprocess.Popen(
            [executable, "-m", "managed_jupyter", "--root", root, "--port", str(MANAGED_PORT)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True, cwd=root,
        )
    for _ in range(40):
        if managed_process(root) is not None:
            return
        time.sleep(0.25)
    if old_config is None:
        config_path.unlink(missing_ok=True)
    else:
        config_path.write_bytes(old_config)
    raise JupyterAdminError("JupyterLab did not restart; the previous password configuration was restored.")
