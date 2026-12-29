# GitHub and single-VM demo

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
  CLI. Set `CLIOSIGHT_GENAI_PYTHON` for a separate environment. This installer
  does not provision them or schedule GenAI runs.
- Public HTTPS, reverse proxy, backups and live Linux verification are pending.
- The lock targets Python dependencies, not OS packages. To refresh it after
  manifest changes use `uv` 0.13.15 and the command in the lock header. Review
  changes and retest on the target VM before upgrading.
