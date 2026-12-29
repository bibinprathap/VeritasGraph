# Disposable Studio

Everyone can administer this shared demo, including deleting data. Use only synthetic content. The daily restart discards all demo changes. External models, remote APIs and private services are unavailable. The private Studio must use a separate origin and port.

On Linux with Docker, socat, systemd user services and a checkout at ~/VeritasGraph, run from the repository root.

```sh
docker build -f veritasgraph_mcp/Dockerfile -t veritasgraph-mcp:local-check .
deploy/public-demo/build.sh
systemd-run --user --unit=vg-public-check --collect "$PWD/deploy/public-demo/run.sh" 18201
# After /ready responds, test the disposable instance.
.venv/bin/python deploy/public-demo/check.py
systemctl --user stop vg-public-check
```

With loopback port 8200 free, enable the public backend before starting the tunnel.

```sh
systemctl --user enable --now "$PWD/deploy/public-demo/veritasgraph-public.service"
curl -i http://127.0.0.1:8200/ready
```

Check for the X-Studio-Demo header with value disposable. Enable user lingering for boot startup. The tunnel launcher waits for that header when the user unit is enabled. The container runs with an isolated network, no host credentials, a read-only root, tmpfs data and a dedicated socket directory. Run the build script and restart the user unit after updating code. Stop the tunnel before disabling the unit or switching to private Studio.

## Local inference

The host requires the repository's .venv with Studio dependencies and Ollama on 127.0.0.1:11434. The launcher starts inference.py on a private Unix socket. The container still has no IP network access. The gateway accepts only local model discovery, text chat and embeddings for the explicit model list in inference.py. Public clients cannot set runtime options. The demo allows one inference at a time and up to 20 starts per minute, with a 4096-token chat context and 768-token output limit. Sample agents use qwen2.5:7b. Prompts are shared demo content, so never enter sensitive information.
