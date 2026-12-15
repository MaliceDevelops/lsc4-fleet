"""Builds the portal's scripts: portal-src/**/*.ts compiles to portal/js/ (npm ci, then npm run build).

start.cmd and start.command run this (scripts/config.py --build-portal) before they start the portal, and it builds only when
the build is missing or older than what it is built from. The portal serves no /js/ file while it is (server.py), so
a page never runs code older than its source: it shows how to build instead.

npm is found on your own PATH (config.FIND_PATH), as start.cmd finds Python. It installs only what package-lock.json
pins (npm ci checks each package's hash) and runs no package's install scripts. Both npm files are in portal-src/,
and so is what npm installs (node_modules/).
"""
import os, shutil, subprocess
from lsc4fleet.core import config

SOURCES = config.HERE + '/portal-src'
OUTPUT = config.HERE + '/portal/js'
NPM_FILES = (SOURCES + '/package.json', SOURCES + '/package-lock.json')   # a new TypeScript is a new build too
NO_NODE = ('The portal\'s pages are built with Node.js, and none was found: install it from nodejs.org (the LTS), '
           'then run this again.')


def _files(folder, endings):
    """Every file under `folder` whose name ends with one of `endings`, outside node_modules/ (what npm installs)."""
    for root, folders, names in os.walk(folder):
        folders[:] = [f for f in folders if f != 'node_modules']
        for name in names:
            if name.endswith(endings):
                yield os.path.join(root, name)


def stale():
    """Whether portal/js/ is missing, or older than a file it is built from (tsc writes every output on each build)."""
    built = [os.path.getmtime(f) for f in _files(OUTPUT, '.js')]
    if not built:
        return True
    sources = [*_files(SOURCES, ('.ts', '.json')), *NPM_FILES]
    newest_source = max((os.path.getmtime(f) for f in sources if os.path.exists(f)), default=0)
    return newest_source > max(built)


def build():
    """npm ci, then npm run build, in portal-src/. Returns what went wrong, or '' when it built."""
    npm = shutil.which('npm', path=config.FIND_PATH)
    if not npm:
        return NO_NODE
    # start.cmd keeps only Windows' own folders on PATH: npm and the build find node beside npm, where Node.js put both
    env = dict(os.environ, PATH=os.path.dirname(npm) + os.pathsep + os.environ.get('PATH', ''))
    for step in (['ci', '--ignore-scripts', '--prefer-offline', '--no-audit', '--no-fund'], ['run', 'build']):
        if subprocess.run([npm, *step], cwd=SOURCES, env=env).returncode:
            return 'npm %s failed: its output is above.' % step[0]
    return ''


def main():
    """start.cmd's step: builds when needed. Exit status 1 when the pages couldn't be built."""
    if not stale():
        return 0
    print('Building the portal\'s pages (portal-src to portal/js) ...', flush=True)
    problem = build()
    if problem:
        print(problem)
        return 1
    return 0
