# Top folder: only what a person needs there (design, approved 12-15)

## Why

The top folder held 21 files. Most are run by the fleet or the portal by path, or only build the pages; a person
opening the repo should see how to start it and where the rest lives.

## Layout

```
start.cmd, start.command        double-click to start
fleet.py                        the one command: --up, --stop, --status, --portal
README.md
requirements.txt, litellm-requirements.txt
lsc4fleet/ portal/ portal-src/ sandbox/ tests/ docs/
scripts/   config.py harness.py holders.py report.py sandbox.py server.py gx.py lock-ai-settings.cmd xbox-cl.sh
settings.json, state/           yours, not in git
```

- `package.json`, `package-lock.json` (and so `node_modules/`) move into `portal-src/`, beside the TypeScript they build.
- `SETUP-AGENT.md` and `CONTRIBUTING.md` move into `docs/`; README links there (GitHub finds CONTRIBUTING in docs/).

## Goals, non-goals

- Goal: every caller follows the files: start.cmd and start.command, the fleet's and portal's runs by path, the
  folder check, the tests, the GitHub check, the docs and the commands they print.
- Non-goal: changing what any command does. Only where it lives, and so the path people type.
- Kept on purpose: `fleet.py` (start.cmd, every documented command, and the fleet finds its own processes by
  `<folder>/fleet.py`); both requirements files (start.cmd installs one by name, the fleet the other by its path).

## Costs (accepted)

- Teammates' saved commands change: `python -I config.py --setup` becomes `python -I scripts/config.py --setup`;
  building the pages runs npm in `portal-src/`.
- The portal's process is found by `<folder>/scripts/server.py` now, so going live stops the old portal too.

## Builder's calls

- Each script finds the app's folder as its own folder's parent.
- The portal's build check skips `portal-src/node_modules/`, as do the line-length test and the folder check's globs.
- The URL `/lock-ai-settings.cmd` stays; the portal reads the file from `scripts/`.
