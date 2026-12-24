# daemon — `modelctl` and the runtimes behind the plugins

The Python side of Workbench: the model catalog (`modelctl.py`), its loopback HTTP transport
(`modelctld.py`, served on `127.0.0.1:8077`), and the runtime scripts the `/v1/generate/*`
routes run as job subprocesses.

| File | Owns | Used by |
|---|---|---|
| `modelctl.py` | the catalog: `pull`, `mv`, `rm`, `ls`, `link`, `unlink`, `resolve()` | everything |
| `modelctld.py` | HTTP routes, jobs, the embed worker | every daemon-backed plugin |
| `mcp_mount.py` | `POST /mcp`: S2 (`modelctl_mcp`) served in-process | MCP clients (sesli) |
| `asr.py` | mlx-whisper, parakeet-mlx | `transcribe` |
| `embed.py` | chunker, SQLite index, search worker | `vault-search` |
| `text.py` | mlx-lm | `vault-search` (answer fallback) |
| `image.py` | mflux: generate, edit, upscale | `image-gen` |
| `image_gen.py` | diffusers: a standalone CLI, not wired to the daemon | — |

The full reference, including flags, routes and troubleshooting, is `MANUAL.md` in the vault at
`02_Projects/Huggingface/`.

## LM Studio links

`modelctl link <repo>` shows a catalog model in LM Studio through a symlink in its model folder (read from
`~/.lmstudio/settings.json`), so nothing is copied; `modelctl unlink <repo>` removes the link and keeps the model.
It takes MLX and GGUF weights; `--force` skips that check. `mv` repoints the link and `rm` removes it. After pulling
a new revision, run `link` again. Files LM Studio downloaded itself, and links made elsewhere, are never touched.

## Where things live

Only the source is here. The environment and personal data are not in the repo:

- **venv**: `~/work/tools/huggingface/.venv` (Python 3.12, managed with `uv`).
  `requirements.txt` is its `uv pip freeze`. Refresh it whenever a runtime adds a dependency.
- **`modelctl` on PATH**: `~/bin/modelctl`, a shim that runs this folder's `modelctl.py` with that
  venv's Python.
- **Test audio**: `~/work/tools/huggingface/samples/`. It holds personal recordings and is never
  committed.

The daemon runs whatever is checked out here. Restart `modelctl serve` after switching branches.

## `/mcp`

`POST /mcp` serves S2, the `modelctl_mcp` MCP server (spec 2026-07-28, stateless), in-process.
The daemon's guard runs first; S2 then reaches the `/v1` routes directly, not over HTTP.
S2 lives in `~/work/WS/modelctl-mcp` and is installed editable into the daemon's venv:

```bash
uv pip install -e ~/work/WS/modelctl-mcp --python ~/work/tools/huggingface/.venv/bin/python
launchctl kickstart -k gui/$(id -u)/org.cagdasmert.modelctld
```

Without it, `/mcp` answers 503 with that command as its hint, and every `/v1` route works as before.

## Tests

stdlib `unittest`. Weights are never loaded, because the runtimes are injected or faked:

```bash
cd daemon && ~/work/tools/huggingface/.venv/bin/python -m unittest discover -s tests
```
