"""Function sizes shared by the progress table, claim picker and per-agent work routing."""
from lsc4fleet.core import config

SIZES = [(0, 32, 'up to 32 B'), (33, 64, '33-64 B'), (65, 128, '65-128 B'), (129, 192, '129-192 B'),
         (193, 256, '193-256 B'), (257, 512, '257-512 B'), (513, 1024, '513 B-1 KB'), (1025, 2048, '1-2 KB'),
         (2049, 4096, '2-4 KB'), (4097, None, 'over 4 KB')]
# Stable keys in settings.json. The table also counts unknown sizes in the first bar, but they aren't claimable.
BANDS = {('%d-%d' % (max(1, lo), hi) if hi else '%d+' % lo): (max(1, lo), hi, label) for lo, hi, label in SIZES}
DEFAULT_MAX = 256


def for_agent(name):
    return next((a for a in config.load().get('agents', []) if a['name'] == name), {})


def suggested(agent):
    """Initial claim sizes for a CLI model. Existing agents keep their exact settings until explicitly edited."""
    model = (agent.get('api_model') or '').lower()
    choices = config.PRESETS.get(agent.get('connect'), {}).get('size_defaults', [])
    return next((bands[:] for part, bands in choices if part in model), None)


def selected(agent):
    """No saved selection means the old exact byte limits, including partial bands until the user edits them."""
    if 'size_bands' in agent:
        return validate(agent['size_bands'])
    start = int(agent.get('min_bytes') or 1)
    end = int(agent.get('max_bytes') or DEFAULT_MAX)
    return [k for k, (lo, hi, _) in BANDS.items() if lo <= end and (hi is None or hi >= start)]


def validate(bands):
    if (not isinstance(bands, list) or any(not isinstance(k, str) or k not in BANDS for k in bands)
            or len(set(bands)) != len(bands)):
        raise ValueError('Choose each function size range at most once.')
    return [k for k in BANDS if k in bands]


def ranges(agent):
    if 'size_bands' not in agent:
        return ((int(agent.get('min_bytes') or 1), int(agent.get('max_bytes') or DEFAULT_MAX)),)
    return tuple(BANDS[k][:2] for k in selected(agent))


def band(size):
    return next((k for k, (lo, hi, _) in BANDS.items() if lo <= size and (hi is None or size <= hi)), None)


NEAR_PRIORITY = ('near', 'normal', 'no_near')   # near: shared near misses first; no_near: functions without one first


def near_priority(agent):
    """How this agent orders rows with and without a shared near miss when claiming a new batch."""
    choice = agent.get('near_priority')
    if choice in NEAR_PRIORITY:
        return choice
    if 'near_first' in agent:   # older saved boolean
        return 'near' if agent.get('near_first') is True else 'normal'
    return 'near'


def targets(agents):
    return [a['name'] for a in agents if a.get('enabled', True) and not a.get('helps')]


def rules(agent):
    return dict(size_bands=selected(agent), routes=agent.get('routes', {}),
                min_bytes=agent.get('min_bytes'), max_bytes=agent.get('max_bytes'))


def apply(agent, changes, agents, previous=None):
    """Only enabled agents may be destinations. Routes are finite lists, never followed recursively."""
    bands = validate(changes.get('size_bands'))
    routes = changes.get('routes', {})
    if not isinstance(routes, dict) or any(k not in bands for k in routes):
        raise ValueError('Routes must refer to selected sizes.')
    allowed = set(targets(agents)) - {agent['name']}
    disabled = {a['name'] for a in agents if not a.get('enabled', True) and not a.get('helps')}
    for key, route in routes.items():
        if not isinstance(route, dict) or not route or set(route) - {'first', 'miss'}:
            raise ValueError('Choose a first agent or an agent for misses.')
        # Temporarily disabling a destination keeps its saved assignments, which visit() skips until re-enabled.
        saved = (previous or {}).get('routes', {}).get(key, {})
        if any(not isinstance(v, str) or v not in allowed and not (v in disabled and saved.get(k) == v)
               for k, v in route.items()):
            raise ValueError('%s: choose another enabled agent for %s.' % (agent['name'], BANDS[key][2]))
        if len(set(route.values())) != len(route):
            raise ValueError('Choose different agents for the first try and the final retry.')
    for k in ('min_bytes', 'max_bytes', 'routes'):
        agent.pop(k, None)
    agent['size_bands'] = bands
    if routes:
        agent['routes'] = routes
