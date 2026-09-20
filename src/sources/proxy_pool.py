"""Private, run-scoped Mihomo pool for public publisher pages."""

import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time
from urllib.parse import parse_qs, unquote, urlsplit

import requests
import yaml

from config import DATA_DIR


class PoolUnavailable(RuntimeError):
    """The pool cannot supply a usable route without changing paper state."""


def _decode(value):
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4)).decode()


def _ss_node(link):
    if not link.startswith('ss://'):
        raise ValueError('Unsupported subscription link type')
    raw = link[5:].split('#', 1)[0]
    if '@' not in raw:
        raw = _decode(raw.split('?', 1)[0])
    parsed = urlsplit('ss://' + raw)
    credentials = unquote(parsed.netloc.rsplit('@', 1)[0])
    if ':' not in credentials:
        credentials = _decode(credentials)
    cipher, password = credentials.split(':', 1)
    node = dict(type='ss', server=parsed.hostname, port=parsed.port,
                cipher=cipher, password=password)
    plugin = parse_qs(parsed.query).get('plugin', [])
    if plugin:
        parts = plugin[0].split(';')
        node['plugin'] = parts[0]
        node['plugin-opts'] = dict(
            part.split('=', 1) if '=' in part else (part, True)
            for part in parts[1:] if part
        )
    return node


def load_nodes(path):
    """Import local nodes without publishing names or credentials.

    Parameters
    ----------
    path : str or Path
        YAML proxy list or plain/base64 Shadowsocks subscription file.

    Returns
    -------
    tuple[dict, int]
        Stable ID to private Mihomo node mapping, and rejected entry count.
    """
    try:
        raw = Path(path).read_text().strip()
        payload = yaml.safe_load(raw)
        if isinstance(payload, dict):
            entries = payload.get('proxies', [])
            if not isinstance(entries, list):
                raise ValueError()
        elif isinstance(payload, str):
            if not raw.startswith('ss://'):
                raw = _decode(raw)
            entries = raw.splitlines()
        else:
            raise ValueError()
    except Exception:
        raise PoolUnavailable('Cannot read or decode local node file') from None
    nodes, rejected = {}, 0
    for entry in entries:
        try:
            node = _ss_node(entry.strip()) if isinstance(entry, str) else dict(entry)
            node.pop('name', None)
            # Chained nodes would depend on the daily proxy's private groups.
            if (not node.get('server') or not node.get('type')
                    or not 0 < int(node.get('port', 0)) < 65536
                    or node.get('dialer-proxy')):
                raise ValueError()
            stable_id = hashlib.sha256(json.dumps(
                node, sort_keys=True, separators=(',', ':'),
            ).encode()).hexdigest()[:20]
            nodes[stable_id] = dict(node, name=stable_id)
        except Exception:
            rejected += 1
    if not nodes:
        raise PoolUnavailable('No valid independent nodes in local file')
    return nodes, rejected


def pool_settings(raw=None):
    """Validate pool options and apply defaults.

    Parameters
    ----------
    raw : dict, optional
        The source_access.phase_c_pool configuration mapping.

    Returns
    -------
    dict
        Validated options with conservative retry limits.
    """
    defaults = dict(
        enabled=False, publishers=['aps'],
        node_file='/etc/mihomo/providers/MESL.yaml',
        mihomo='/usr/local/bin/mihomo', port=17890, controller_port=19090,
        max_nodes_per_paper=2, node_budget_seconds=80,
        network_cooldown_seconds=900, challenge_cooldown_seconds=86400,
    )
    if raw is not None and not isinstance(raw, dict):
        raise ValueError('source_access.phase_c_pool must be a mapping')
    if set(raw or {}) - set(defaults):
        raise ValueError('Unknown source_access.phase_c_pool option')
    defaults.update(raw or {})
    if not isinstance(defaults['enabled'], bool):
        raise ValueError('phase_c_pool.enabled must be boolean')
    if (not isinstance(defaults['publishers'], list)
            or any(name != 'aps' for name in defaults['publishers'])):
        raise ValueError('phase_c_pool v1 supports only aps')
    for key in ('port', 'controller_port', 'max_nodes_per_paper',
                'node_budget_seconds', 'network_cooldown_seconds',
                'challenge_cooldown_seconds'):
        value = defaults[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f'phase_c_pool.{key} must be a positive integer')
    if (max(defaults['port'], defaults['controller_port']) > 65535
            or defaults['port'] == defaults['controller_port']):
        raise ValueError('Pool ports must be distinct valid TCP ports')
    if defaults['max_nodes_per_paper'] > 2:
        raise ValueError('phase_c_pool allows at most two nodes per paper')
    if defaults['node_budget_seconds'] > 80:
        raise ValueError('phase_c_pool node budget must not exceed 80 seconds')
    for key in ('node_file', 'mihomo'):
        if not isinstance(defaults[key], str) or not defaults[key]:
            raise ValueError(f'phase_c_pool.{key} must be a nonempty path')
    return defaults


def _private_write(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        stream.write(value)
    temporary.replace(path)


class ProxyPool:
    """Own one isolated Mihomo process and persistent route health.

    Parameters
    ----------
    settings : dict
        Validated pool options.
    root : Path, optional
        Private runtime/state directory, normally under ignored data/.
    """

    def __init__(self, settings, root=None):
        self.settings = pool_settings(settings)
        self.root = Path(root or DATA_DIR / 'phase_c_pool')
        self.nodes, self.rejected = load_nodes(self.settings['node_file'])
        self.process = self.lock = None
        self.session = requests.Session()
        self.session.trust_env = False
        self.state = {'nodes': {}, 'publishers': {}}
        self.state_path = self.root / 'state.json'
        self.selected = None
        self.secret = secrets.token_urlsafe(32)

    @property
    def proxy(self):
        """dict: Explicit local browser proxy for this private instance."""
        return {'server': f"http://127.0.0.1:{self.settings['port']}"}

    def _api(self, method, path, **kwargs):
        if self.process is None or self.process.poll() is not None:
            raise PoolUnavailable('Private Mihomo process is not running')
        try:
            response = self.session.request(
                method,
                f"http://127.0.0.1:{self.settings['controller_port']}{path}",
                headers={'Authorization': f'Bearer {self.secret}'},
                timeout=2, **kwargs,
            )
            response.raise_for_status()
            return response
        except requests.RequestException:
            raise PoolUnavailable('Private Mihomo controller unavailable') from None

    def __enter__(self):
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.root.chmod(0o700)
            self.lock = (self.root / 'run.lock').open('a')
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise PoolUnavailable(
                    'Another pool run owns the runtime lock') from None
            if self.state_path.exists():
                try:
                    self.state = json.loads(self.state_path.read_text())
                    if not all(isinstance(self.state.get(key), dict)
                               for key in ('nodes', 'publishers')):
                        raise ValueError()
                except Exception:
                    raise PoolUnavailable(
                        'Pool state is invalid; inspect state.json') from None
            for port in (self.settings['port'], self.settings['controller_port']):
                with socket.socket() as probe:
                    try:
                        probe.bind(('127.0.0.1', port))
                    except OSError:
                        raise PoolUnavailable(
                            'A configured pool port is occupied') from None
            config = {
                'mixed-port': self.settings['port'], 'bind-address': '127.0.0.1',
                'allow-lan': False, 'mode': 'rule', 'log-level': 'silent',
                'tun': {'enable': False},
                'external-controller': f"127.0.0.1:{self.settings['controller_port']}",
                'secret': self.secret, 'proxies': list(self.nodes.values()),
                'proxy-groups': [{'name': 'papers', 'type': 'select',
                                  'proxies': sorted(self.nodes)}],
                'rules': ['MATCH,papers'],
            }
            config_path = self.root / 'config.yaml'
            _private_write(config_path, yaml.safe_dump(config))
            command = [self.settings['mihomo'], '-d', str(self.root),
                       '-f', str(config_path)]
            env = {key: value for key, value in os.environ.items()
                   if key.lower() not in ('http_proxy', 'https_proxy', 'all_proxy',
                                          'no_proxy', 'safe_paths')}
            checked = subprocess.run(command + ['-t'], env=env,
                                     stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, timeout=15)
            if checked.returncode:
                raise PoolUnavailable('Mihomo rejected generated configuration')
            self.process = subprocess.Popen(command, env=env,
                                            stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    self._api('GET', '/version')
                    return self
                except PoolUnavailable:
                    if self.process.poll() is not None:
                        break
                    time.sleep(0.1)
            raise PoolUnavailable('Private Mihomo startup failed')
        except BaseException as error:
            self.__exit__(None, None, None)
            if isinstance(error, (PoolUnavailable, KeyboardInterrupt, SystemExit)):
                raise
            raise PoolUnavailable('Private Mihomo initialization failed') from None

    def __exit__(self, *_args):
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
            self.process = None
        self.session.close()
        if self.lock is not None:
            self.lock.close()
            self.lock = None

    def choose(self, publisher, excluded=()):
        """Choose a non-cooled route, preferring the last successful node.

        Parameters
        ----------
        publisher : str
            Publisher key.
        excluded : iterable, optional
            Nodes already attempted for this paper.

        Returns
        -------
        str
            Stable node identifier.
        """
        now = time.time()
        source = self.state['publishers'].get(publisher, {})
        if source.get('retry_after', 0) > now:
            raise PoolUnavailable('Publisher is waiting for Retry-After')
        candidates = []
        for node in sorted(self.nodes):
            global_health = self.state['nodes'].get(node, {})
            source_health = source.get('nodes', {}).get(node, {})
            if (node not in excluded
                    and global_health.get('retry_after', 0) <= now
                    and source_health.get('retry_after', 0) <= now):
                candidates.append(node)
        if not candidates:
            raise PoolUnavailable('No eligible pool node remains')
        preferred = source.get('preferred')
        return preferred if preferred in candidates else candidates[0]

    def select(self, node):
        """Select a route after the caller has closed the previous browser.

        Parameters
        ----------
        node : str
            Stable node identifier from this run's snapshot.
        """
        if node not in self.nodes:
            raise PoolUnavailable('Unknown pool node')
        if self.selected != node:
            self._api('DELETE', '/connections')
            self._api('PUT', '/proxies/papers', json={'name': node})
            self.selected = node

    def record(self, publisher, node, outcome, elapsed=0, retry_after=None):
        """Persist success or cooldown without exposing node credentials.

        Parameters
        ----------
        publisher, node, outcome : str
            Source, stable route ID and classified outcome.
        elapsed : float, optional
            Attempt duration in seconds.
        retry_after : float, optional
            Absolute epoch deadline for an HTTP 429 response.
        """
        now = time.time()
        source = self.state['publishers'].setdefault(publisher, {})
        item = source.setdefault('nodes', {}).setdefault(node, {})
        item.update(last_outcome=outcome, elapsed=round(elapsed, 3), updated=now)
        if outcome == 'success':
            source['preferred'] = node
            item.update(last_success=now, failures=0, retry_after=0)
            self.state['nodes'].pop(node, None)
        elif outcome in ('network', 'challenge'):
            item['failures'] = item.get('failures', 0) + 1
            if outcome == 'network':
                self.state['nodes'][node] = {
                    'retry_after': now + self.settings['network_cooldown_seconds']}
            else:
                item['retry_after'] = now + self.settings['challenge_cooldown_seconds']
        elif outcome == 'rate_limited':
            source['retry_after'] = retry_after or now + 3600
        _private_write(self.state_path, json.dumps(self.state, indent=2))
