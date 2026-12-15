# Working on the fleet

Several people change this repo at once. These rules keep PRs small and out of each other's way.

## Run the tests

```
python -m unittest discover -s tests
```

That runs every test file in `tests/` and each module's built-in `--selftest` (fleet.py's are in `tests/fleet_checks.py`). It takes about 3 minutes, needs no GitHub
login, keys, XDK or game image, and must pass before you open a PR. GitHub runs the same command on every PR.

One file: `python -I tests/test_portal.py`.

## A change, start to finish

1. Branch from `main`. One feature or fix per branch.
2. New logic gets a test in `tests/` that fails without your change.
3. Run the tests. Open a PR to `main` with what changed and why.
4. Never commit `settings.json`, `keys.json`, `state/` or anything with a key, token, email address or a path of your PC.

## Don't edit a running fleet

The fleet reads some of its own files while it runs (the picker patch reads `lsc4fleet/overnight.py`'s source). Stop it, update, then
start it again: `python -I fleet.py --stop`, pull, `python -I fleet.py --up`.

## Writing code here

- Comments say *why* the code is the way it is. What changed when, and who asked, goes in the commit message.
- Lines stay under 120 characters. One statement per line.
- Names say what a thing is: `state_dir`, not `T`.

## Where things are

See section 6 of [AUDIT_REFACTOR_PLAN.md](AUDIT_REFACTOR_PLAN.md) for the layout we are moving to, and section 7 for the
order. While a big file is being split up, the team agrees on a short freeze for it: no PRs that touch it until the split
lands.
