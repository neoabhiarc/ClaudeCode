# Rushes, online demo

Plug in a drive and Rushes sorts the footage into trips. Keep or skip each shot, put the keepers in order and save the film. This folder is a demo of its screens with sample footage. The code that reads real drives is not included.

Run it: `python3 server.py`, then open http://localhost:8765

Deployed on Render as a Python web service. No packages to install.

- Build command: `python -m py_compile server.py`
- Start command: `python server.py`
- Health check: `/healthz`

Each visitor connects sample drives and makes their own film drafts. Videos are made in the visitor's browser. They live in memory and disappear after two quiet hours or a restart.

Photo credits are in [CREDITS.md](CREDITS.md).
