# Armada Fee Model

Collaborative **IPython / JupyterLite** model for Armada fees, built from the [Armada fee model Google Sheet](https://docs.google.com/spreadsheets/d/1adeKHXRMUu5RU7BWUQt1v36AEw3yR0HJHAbIQhU4zF8/edit?usp=sharing) (27 Nov 2026, Ethereum baselines: Railgun, Privacy Pools v1, Privacy Pools v2).

- **Live browser IPython SPA (GitHub Pages):**
  - Single-notebook view: https://afdudley.github.io/armada-fee-model/notebooks/index.html?path=armada_fee_model.ipynb
  - Full JupyterLab workspace: https://afdudley.github.io/armada-fee-model/lab/index.html?path=armada_fee_model.ipynb
- **One authoritative core:** `content/model.py` + `content/data.json` run identically in GitHub Pages (JupyterLite / Pyodide), local JupyterLab / Voilà, and GitHub Codespaces.

## Repo layout

```text
content/
  data.json                # Canonical sheet data + cached reference checks
  model.py                 # Authoritative baseline formulas (pure Python, parity-verified)
  armada_fee_model.ipynb   # Modular IPython notebook (DataFrames, levers, Plotly, v2 sandbox)
extract_sheet.py           # Re-extract content/data.json from the Google Sheet
jupyter-lite.json          # JupyterLite + Pyodide config (numpy, scipy, pandas preloaded)
pyproject.toml             # Local / Codespaces / JupyterLite build dependencies
.github/workflows/deploy.yml # CI parity & stripped-output checks + GitHub Pages deploy
```

## Collaborating on a new model

1. **Keep model math in `.py` modules** (e.g., extend `content/model.py` or add `content/model_v2.py`) so GitHub PR diffs are clean Python.
2. **Use `content/armada_fee_model.ipynb`** to slice DataFrames, tune levers interactively, plot comparisons against baseline `S1–S4`, and explore sensitivities.
3. **Clear notebook outputs before committing** — CI checks both baseline parity (`python3 content/model.py`) and stripped notebook outputs on every PR.

## Local development

```bash
# Run JupyterLab locally
uv run --extra dev jupyter lab content/armada_fee_model.ipynb

# Or run as a local Voilà single-page app
uv run --extra dev voila content/armada_fee_model.ipynb

# Verify baseline parity against the Google Sheet
python3 content/model.py

# Re-sync content/data.json from the live Google Sheet
python3 extract_sheet.py --fetch
```

Or click **Code → Codespaces → Create codespace** on GitHub to edit, run IPython, and push PRs directly from the browser.
