# Rushes, online demo

Rushes finds travel footage you already shot, sorts it into trips and gets one film at a time to the edit. This folder is a demo of its screens with sample footage. The code that reads real drives is not included.

Run it: `python3 server.py`, then open http://localhost:8765

Deployed on Render as a Python web service. No packages to install.

- Build command: `python -m py_compile server.py`
- Start command: `python server.py`
- Health check: `/healthz`

Each visitor gets their own stars, notes and progress. They live in memory and disappear after two quiet hours or a restart.

Photo credits are in [CREDITS.md](CREDITS.md).
