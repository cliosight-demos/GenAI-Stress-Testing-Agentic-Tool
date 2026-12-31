# Private VM deployment

## Before the first push

Use a **private, empty** GitHub repository. Run from the project root in every
new checkout before staging notebooks; Git does not clone filter configuration.

```sh
git config --local filter.cliosight-notebook.clean 'python3 -I -X utf8 deploy/clean_notebook.py'
git config --local filter.cliosight-notebook.smudge cat
git config --local filter.cliosight-notebook.required true
git status --short -uall
```

The clean filter removes notebook outputs, execution counts and cell metadata,
not source, Markdown or credentials. Review the index; keep private copies of
local outputs before switching branches or replacing notebooks.

```sh
git add .gitignore .gitattributes README.md *.py automation*_schema.json requirements*.txt sample-sales.csv
git add deploy docs examples static templates tests
git add notebooks/automation_demo.ipynb notebooks/cliosight_methods_demo.ipynb notebooks/finance_collections_demo.ipynb
git diff --cached --name-only
git diff --cached -- '*.ipynb'
git diff --cached --check
```

Check for private data, paths, credentials and unexpected files. Never force-add
the instance, environment files, personal handoff, working copies, models or
database backups. Once reviewed, commit locally, add the empty private remote
and push `main`. Record the resulting commit ID for the VM.

## First installation

Target: one Ubuntu 24.04 LTS **x86-64** VM, Python 3.12, 4 vCPU, 16 GiB RAM,
100 GB SSD. No containers or cloud services are required. This is a private
SQLite demo accessed over SSH, not an internet-facing deployment. Allow SSH
only from trusted addresses. Do not expose ports 5000, 8888 or 11434.

An administrator installs prerequisites:

```sh
sudo apt-get update
sudo apt-get install -y git python3.12 python3.12-venv ca-certificates
```

Use a dedicated non-root Linux login with read access to the private repository.
Replace the placeholders; do not put passwords or tokens in the clone URL.

```sh
git clone <private-repository-SSH-URL> "$HOME/cliosight-demo"
cd "$HOME/cliosight-demo"
git switch --detach <reviewed-commit-id>
python3.12 -m deploy.linux install
.venv-linux/bin/python -m deploy.linux account
```

The installer uses the exact versions and wheel hashes in [linux.lock](linux.lock),
checks installed dependencies and initializes SQLite. It needs network access
to the Python package index, not to any model provider. The account command
prompts privately; it never resets an existing password. Web registration is
closed. A fresh clone has **no** Mac accounts, data or signing key.

State defaults to `~/.local/share/cliosight` (mode 700), outside Git. Re-running
installation preserves it. Back up that directory privately with both services
stopped before upgrades. Run tests in separate disposable state, **not** the
live instance:

```sh
CLIOSIGHT_INSTANCE="$(mktemp -d)" .venv-linux/bin/python -m unittest discover -s tests
```

## Start and verify

From the VM user's login session with systemd available:

```sh
mkdir -p ~/.config/systemd/user
install -m 644 deploy/cliosight@.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now cliosight@web cliosight@worker
systemctl --user status cliosight@web cliosight@worker --no-pager
```

For automatic startup without an active login, the VM administrator can enable
lingering for the dedicated user with `sudo loginctl enable-linger USERNAME`.
Alternatively, start `.venv-linux/bin/python -m deploy.linux web` and
`.venv-linux/bin/python -m deploy.linux worker` in separate terminals.

On your Mac, forward a separate local port to avoid the local demo:

```sh
ssh -N -L localhost:5500:127.0.0.1:5000 USERNAME@VM
```

Open **http://localhost:5500** in a fresh browser profile supporting secure
cookies on localhost. Sign in and confirm registration is unavailable. Test a
sample CSV upload and a manual non-AI workflow. Check errors with
`journalctl --user -u cliosight@web -u cliosight@worker -n 50 --no-pager`.
Do not disable secure cookies to expose the site over HTTP.

Optional service settings go in `~/.config/cliosight/demo.env` (mode 600,
`KEY=value` lines). Keep both services and the installation/account commands
on the same `CLIOSIGHT_INSTANCE` if changing it. On updates, stop both units,
switch to a reviewed commit, rerun installation, reinstall the unit and
restart both. For a clean dependency rebuild, move the stopped `.venv-linux`
aside before reinstalling. Never move the live data into the checkout.

## GenAI-enabled VM

The base installation above deploys Cliosight only. Add the optional GenAI
stress-testing UI, local Ollama targets and Copilot SDK using this section.
This is a private, single-user VM setup reached through SSH port forwarding,
not a public deployment. Do not expose ports 5000, 8765 or Ollama's 11434.

### Hardware and model prerequisites

The 4-vCPU, 16-GiB VM profile above is a starting point for the Cliosight
reporting app, not a guarantee of usable local inference. Size the VM for the
largest Ollama model you intend to run; GPU/VRAM availability, model
quantization and concurrent workloads affect memory needs and performance.
Validate each model on the chosen host before scheduling comparisons.

Install Ollama for Linux using its
[official installation instructions](https://github.com/ollama/ollama/blob/main/docs/linux.mdx).
Keep the Ollama service on loopback and download only the reviewed target
models you plan to compare:

```sh
ollama pull qwen3.6:27b
ollama pull gemma3:4b
ollama list
```

Confirm the selected Ollama service can see the downloaded models. The
application rejects remote Ollama endpoints and does not download models on
your behalf.

### Install the GenAI environment and SDK

Use the same dedicated, unprivileged Linux account that runs Cliosight. Install
the current Copilot CLI for Linux using
[GitHub's official instructions](https://docs.github.com/copilot/how-tos/set-up/install-copilot-cli),
then sign in interactively as that account. The selected Copilot subscription
must permit the models used by the reviewer committee; model calls send prompts
to GitHub and may consume credits. Never place login credentials or tokens in
the repository or shell history.

Create a separate Python environment for GenAI and install the repository's
pinned Copilot SDK dependency:

```sh
cd "$HOME/cliosight-demo/integrations/genai-stress-testing"
python3.12 -m venv "$HOME/.venvs/cliosight-genai"
"$HOME/.venvs/cliosight-genai/bin/python" -m pip install -r requirements.txt
command -v copilot
copilot login
```

Record and review the Copilot CLI version for this VM. The Python SDK is pinned
by `requirements-copilot.txt`; the CLI is installed separately and is not
managed by the base installer.

Install Docker using its
[official Ubuntu instructions](https://docs.docker.com/engine/install/ubuntu/),
grant access only to the dedicated account that runs the GenAI checks, and
pre-pull the exact offline sandbox image:

```sh
docker pull python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
docker image inspect python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
```

Code checks use this image with networking disabled and do not pull images at
run time. Docker group membership grants broad host access; treat the dedicated
GenAI account accordingly.

### Configure and run

Add these entries to the private `~/.config/cliosight/demo.env` file used by
the Cliosight services. Replace the sample account ID with the actual owner ID
from the VM's database, and update the CLI path to the result of `command -v
copilot`. Keep this file mode 600.

```dotenv
CLIOSIGHT_GENAI_PYTHON=/home/USERNAME/.venvs/cliosight-genai/bin/python
CLIOSIGHT_GENAI_UI_OWNER_ID=1
COPILOT_CLI_PATH=/home/USERNAME/.local/bin/copilot
```

`CLIOSIGHT_GENAI_PYTHON` lets the Cliosight worker call the SDK-enabled Python
environment. Restart the web and worker units after changing `demo.env`:

```sh
systemctl --user restart cliosight@web cliosight@worker
```

Install the optional loopback-only GenAI UI service:

```sh
install -m 644 deploy/cliosight-genai@.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now cliosight-genai@ui
systemctl --user status cliosight-genai@ui --no-pager
```

Forward both application ports from your workstation. The local ports 5000
and 8765 must be unused; stop local development servers first. Keep the
application host name `127.0.0.1` so the shared sign-in cookie works:

```sh
ssh -N \
  -L 127.0.0.1:5000:127.0.0.1:5000 \
  -L 127.0.0.1:8765:127.0.0.1:8765 \
  USERNAME@VM
```

Open `http://127.0.0.1:5000`, sign in to Cliosight, then open
`http://127.0.0.1:8765`. The GenAI UI is owner-authenticated and bound to
loopback on the VM. Verify model access with `ollama list`, Copilot login and
discovery in the UI, and the sandbox image with `docker image inspect` before
running evaluations. Never run baseline evaluations merely as a deployment
health check; they call models and may incur Copilot usage.

## Boundaries and maintenance

- Jupyter dependencies are installed, but Lab is not started. Shared notebook
  execution, OS isolation, quotas and benchmarking three simultaneous kernels
  remain separate VM work. Do not run shared code under the app user.
- MySQL and Postfix are optional, not provisioned. The existing
  [mail installer](install_mail_server.sh) changes system mail configuration;
  review separately and match `CLIOSIGHT_USER` to the worker login.
- AI features require separately provisioned local Ollama and the approved
  model. Nothing here downloads models or connects to cloud AI.
- The optional [GenAI pipeline](../CLIOSIGHT_GUIDE.md#manual-genai-pipeline) additionally
  needs its Python 3.11+ dependencies, Docker image and authenticated Copilot
  CLI. Set `CLIOSIGHT_GENAI_PYTHON` for a separate environment; see
  [GenAI-enabled VM](#genai-enabled-vm) for setup. This installer does not
  provision these dependencies or schedule GenAI runs.
- Public HTTPS, reverse proxy, backups and live Linux verification are pending.
- The lock targets Python dependencies, not OS packages. To refresh it after
  manifest changes use `uv` 0.13.15 and the command in the lock header. Review
  changes and retest on the target VM before upgrading.
