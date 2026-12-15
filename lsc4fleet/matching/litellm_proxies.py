"""LiteLLM proxies: one per worker that needs one, in a venv of their own (LITELLM_REQ pins the version), each
with its config and admin key in state/."""
import hashlib, json, os, re, secrets, shutil, subprocess, sys
from lsc4fleet.core import config


SECRET_REF = re.compile(r'(?i)os\.environ|(?:^|/)oidc/')   # LiteLLM reads os.environ/NAME and oidc/env|file/... as secrets


def litellm_config(a):
    """A LiteLLM proxy config for one agent (JSON is YAML). The key comes from LSC4_KEY in the proxy's environment."""
    params = dict(model=a.get('litellm_model') or a.get('api_model'), **(a.get('litellm_params') or {}))
    if a.get('base_url'):
        params['api_base'] = a['base_url']
    if a.get('keys'):
        params['api_key'] = 'os.environ/LSC4_KEY'
    return {'model_list': [{'model_name': a.get('api_model') or 'model', 'litellm_params': params}],
            'litellm_settings': {'drop_params': True}}


LITELLM = 'litellm[proxy]==1.112.2'   # pinned: a new LiteLLM release runs here only once this line and the file below name it
LITELLM_REQ = config.HERE + '/litellm-requirements.txt'   # it and every package it pulls in (botocore[crt] too), each by hash
LITELLM_VENV = config.STATE + '/litellm'
UV = os.path.dirname(config.PY) + '/uv' + config.EXT   # uv as requirements.txt pins it, by its hash, in this app's .venv (start.cmd): Astral
# doesn't sign uv.exe, so the one on your PATH can't be checked as claude, codex and opencode are (SIGNERS)


def litellm_exe(install=False):
    """LiteLLM as LITELLM_REQ pins it, in its own venv. With install (Start fleet, one process for all the fleets): made
    again when that file changed, with uv (UV) pip install --require-hashes, so a package that isn't the one pinned stops it."""
    lx, mark = LITELLM_VENV + '/%s/litellm%s' % (config.VBIN, config.EXT), LITELLM_VENV + '/pinned.sha256'
    h = hashlib.sha256(open(LITELLM_REQ, 'rb').read()).hexdigest()
    try:
        if os.path.exists(lx) and open(mark, encoding='ascii').read() == h:
            return lx
    except OSError:
        pass
    if not install:
        raise OSError("LiteLLM isn't installed as litellm-requirements.txt pins it: press Start fleet")
    shutil.rmtree(LITELLM_VENV, ignore_errors=True)
    # no uv.toml (a parent folder's, yours or C:\ProgramData's) and no UV_ variable steers it: wheels only, from PyPI, each
    # by its hash, into a venv of this app's own Python, run from this folder
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('UV_')}
    if not os.path.isfile(UV):
        raise OSError("uv isn't in this app's .venv: run start.cmd again (it installs uv from requirements.txt)")
    for a in (['venv', '-q', '--no-config', '--python', getattr(sys, '_base_executable', sys.executable), LITELLM_VENV],
              ['pip', 'install', '-q', '--no-config', '--no-build', '--index-url', 'https://pypi.org/simple', '--require-hashes',
               '-r', LITELLM_REQ, '--python', LITELLM_VENV + '/%s/python%s' % (config.VBIN, config.EXT)]):
        r = subprocess.run([UV, *a], cwd=config.HERE, env=env, capture_output=True, text=True, errors='replace', timeout=900, creationflags=config.NOWIN)
        if r.returncode:
            raise OSError('uv %s: %s' % (a[0], (r.stdout + r.stderr).strip()[-300:]))
    with open(mark, 'w', encoding='ascii') as f:
        f.write(h)
    return lx


def proxy_argv(w, info):
    """How to start one worker's LiteLLM proxy; writes its config to state/<worker>/litellm.yaml, with an admin key made
    new for this start: any web page can reach 127.0.0.1, so a fixed key would let one spend the real key behind it."""
    m = info['litellm']['model_list'][0]
    if any(SECRET_REF.search(str(v)) for v in (m['model_name'], m['litellm_params'].get('model'), m['litellm_params'].get('api_base'))):
        raise ValueError("%s: its model or address names os.environ/ or oidc/, which LiteLLM would read as a secret of this "
                         "PC's (and quote in its errors): not started" % w)
    d = '%s/%s' % (config.STATE, w)
    os.makedirs(d, exist_ok=True)
    config.write(d + '/litellm.yaml', dict(info['litellm'], general_settings={'master_key': 'sk-' + secrets.token_urlsafe(32)}))
    return ([litellm_exe(), '--config', d + '/litellm.yaml', '--host', '127.0.0.1', '--port', str(info['port'])], d,
            dict(os.environ, LSC4_KEY=info['key'], PYTHONUTF8='1', PYTHONIOENCODING='utf-8'))


def proxy_key(w):
    """The admin key of worker w's running LiteLLM proxy, as its last start wrote it (proxy_argv)."""
    return json.load(open('%s/%s/litellm.yaml' % (config.STATE, w), encoding='utf-8'))['general_settings']['master_key']
