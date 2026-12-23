"""Route ownership, importer, budgets and stage separation regressions."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from config import CFG
from pipeline import pool_access
from sources.proxy_pool import PoolUnavailable, ProxyPool, load_nodes, pool_settings


@pytest.fixture
def pool(tmp_path):
    source = tmp_path / 'nodes.yaml'
    source.write_text(yaml.safe_dump({'proxies': [
        dict(name='first', type='ss', server='example.org', port=443,
             cipher='aes-128-gcm', password='private'),
        dict(name='second', type='ss', server='example.net', port=443,
             cipher='aes-128-gcm', password='private'),
    ]}))
    instance = ProxyPool({'node_file': str(source)}, root=tmp_path / 'runtime')
    instance.root.mkdir()
    yield instance
    instance.__exit__(None, None, None)


def test_ss_base64_and_yaml_identity(tmp_path):
    credentials = base64.urlsafe_b64encode(b'aes-128-gcm:p@ss:word').decode().rstrip('=')
    link = f'ss://{credentials}@example.org:443#old-name'
    source = tmp_path / 'subscription'
    source.write_text(base64.b64encode((link + '\n' + link).encode()).decode())
    nodes, rejected = load_nodes(source)
    assert len(nodes) == 1 and rejected == 0
    node = next(iter(nodes.values()))
    assert node['password'] == 'p@ss:word'
    node['name'] = 'new-name'
    source.write_text(yaml.safe_dump({'proxies': [node]}))
    assert set(load_nodes(source)[0]) == set(nodes)
    node['password'] = 'changed'
    source.write_text(yaml.safe_dump({'proxies': [node]}))
    assert set(load_nodes(source)[0]) != set(nodes)


def test_ss_plugin_and_invalid_entries(tmp_path):
    source = tmp_path / 'subscription'
    source.write_text('ss://YWVzLTEyOC1nY206cGFzcw@example.org:443?plugin=obfs-local%3Bobfs%3Dhttp\ninvalid')
    nodes, rejected = load_nodes(source)
    assert rejected == 1
    assert next(iter(nodes.values()))['plugin-opts'] == {'obfs': 'http'}
    source.write_text('invalid private secret')
    with pytest.raises(PoolUnavailable, match='Cannot read|No valid') as error:
        load_nodes(source)
    assert 'secret' not in str(error.value)


def test_sticky_success_cooldowns_and_recovery(pool, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr('sources.proxy_pool.time.time', lambda: clock[0])
    first = pool.choose('aps')
    second = pool.choose('aps', [first])
    pool.record('aps', second, 'success', 12)
    assert pool.choose('aps') == second
    pool.record('aps', second, 'challenge')
    assert pool.choose('aps') == first
    assert pool.choose('other', [first]) == second
    pool.record('aps', first, 'network')
    with pytest.raises(PoolUnavailable):
        pool.choose('aps')
    clock[0] += 901
    assert pool.choose('aps') == first
    pool.record('aps', first, 'rate_limited', retry_after=clock[0] + 60)
    with pytest.raises(PoolUnavailable, match='Retry-After'):
        pool.choose('aps')
    clock[0] += 61
    assert pool.choose('aps') == first
    state = json.loads(pool.state_path.read_text())
    assert 'private' not in pool.state_path.read_text()
    assert state['publishers']['aps']['preferred'] == second
    assert pool.state_path.stat().st_mode & 0o777 == 0o600


def test_selector_closes_connections_before_change(pool):
    pool._api = Mock()
    node = pool.choose('aps')
    pool.select(node)
    pool.select(node)
    assert [(call.args[0], call.args[1]) for call in pool._api.call_args_list] == [
        ('DELETE', '/connections'), ('PUT', '/proxies/papers')]


def test_lock_failure_does_not_launch_or_unlock_owner(pool, monkeypatch):
    import fcntl
    owner = (pool.root / 'run.lock').open('a')
    fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
    popen = Mock()
    monkeypatch.setattr('sources.proxy_pool.subprocess.Popen', popen)
    try:
        with pytest.raises(PoolUnavailable, match='lock'):
            pool.__enter__()
        popen.assert_not_called()
        assert pool.lock is None
    finally:
        owner.close()


@pytest.mark.parametrize("paper_budget, expected", [(180, [80, 160]), (100, [80, 100])])
def test_bounded_failover_and_single_success(pool, monkeypatch, paper_budget, expected):
    browser = pool_access.PoolBrowser(pool, 'aps')
    clock = [0.0]
    monkeypatch.setattr(pool_access.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(CFG, 'PUBLISHER_PAPER_BUDGET_SECONDS', paper_budget)
    monkeypatch.setattr(browser, '_launch', lambda node, deadline: None)
    deadlines = []
    def fetch(url, doi, deadline):
        deadlines.append(deadline)
        if len(deadlines) == 1:
            clock[0] = deadline
            raise pool_access.PoolPageFailure('challenge')
        clock[0] += 12
        return SimpleNamespace(doi=doi)
    monkeypatch.setattr(browser, '_page', fetch)
    result = browser.fetch('https://doi.org/10.1103/test', '10.1103/test')
    assert result.doi == '10.1103/test'
    assert deadlines == expected
    assert [event['outcome'] for event in browser.attempts] == ['challenge', 'success']
    assert browser.attempts[1]['switch_reason'] == 'challenge'


def test_429_stops_without_trying_another_node(pool, monkeypatch):
    browser = pool_access.PoolBrowser(pool, 'aps')
    monkeypatch.setattr(browser, '_launch', lambda *args: None)
    def fail(*args):
        raise pool_access.RateLimited(9999999999)
    monkeypatch.setattr(browser, '_page', fail)
    with pytest.raises(pool_access.RateLimited):
        browser.fetch('https://doi.org/x', 'x')
    assert len(browser.attempts) == 1
    with pytest.raises(PoolUnavailable, match='Retry-After'):
        pool.choose('aps')


def test_parse_error_does_not_penalize_node_or_rotate(pool, monkeypatch):
    browser = pool_access.PoolBrowser(pool, 'aps')
    monkeypatch.setattr(browser, '_launch', lambda *args: None)
    def fail(*args):
        raise pool_access.PoolPageFailure('parse')
    monkeypatch.setattr(browser, '_page', fail)
    with pytest.raises(pool_access.PoolPageFailure):
        browser.fetch('https://doi.org/x', 'x')
    assert len(browser.attempts) == 1
    assert not pool.state['nodes']
    assert pool.choose('aps')


def test_ready_page_returns_immediately_and_rejects_stale_page(pool, monkeypatch):
    browser = pool_access.PoolBrowser(pool, 'aps')
    page = Mock(url='about:blank')
    page.goto.return_value = SimpleNamespace(status=200)
    scraper = SimpleNamespace(page=page, html='', parse_page=Mock(
        return_value=SimpleNamespace(doi='10.1103/right', title='Ready', abstract='Text')))
    browser.scraper = scraper
    result = browser._page('https://doi.org/10.1103/right', '10.1103/right',
                           pool_access.time.monotonic() + 80)
    assert result.title == 'Ready'
    page.wait_for_timeout.assert_not_called()
    page.goto.side_effect = TimeoutError()
    scraper.parse_page.reset_mock()
    with pytest.raises(pool_access.PoolPageFailure, match='network'):
        browser._page('https://doi.org/10.1103/next', '10.1103/next',
                      pool_access.time.monotonic() + 80)
    scraper.parse_page.assert_not_called()
    assert scraper.html == ''
    browser.scraper = None


@pytest.mark.parametrize('options', [
    {'max_nodes_per_paper': 3}, {'node_budget_seconds': 81},
    {'publishers': ['optica']}, {'enabled': 'false'},
    {'port': 19090}, {'unknown': True},
])
def test_invalid_configuration(options):
    with pytest.raises(ValueError):
        pool_settings(options)


def test_legacy_pool_setting_cannot_change_production_route(monkeypatch):
    """An old enabled APS pool setting still selects normal Phase C access."""
    from pipeline import phase_c

    papers = [{"doi": "10.1103/test", "page_url": "https://doi.org/10.1103/test"}]
    db = Mock()
    db.get_pending_publisher_papers.return_value = papers
    for name, value in {
        "SKIP_PHASE_C": False, "PUBLISHER_SKIP_IF_CROSSREF_ABSTRACT": False,
        "MAX_PAPERS_PER_PHASE": 0, "PHASE_C_POOL": {"enabled": True},
    }.items():
        monkeypatch.setattr(CFG, name, value)
    scrape = Mock(return_value=len(papers))
    monkeypatch.setattr(phase_c, "_scrape_publisher", scrape)
    monkeypatch.setattr(phase_c.time, "sleep", Mock())
    phase_c.phase_c_publisher(db, [{"publisher": "aps"}])
    scrape.assert_called_once_with(db, "aps", papers)


def test_profile_isolation_reuse_and_launch_environment(pool, monkeypatch):
    scrapers = []
    class FakeScraper:
        def __init__(self, directory):
            self.directory = directory
            self.page = Mock()
            self.close = Mock()
            scrapers.append(self)
        def start_browser(self, proxy, backend):
            self.proxy = proxy
            self.browser_backend = backend
    monkeypatch.setitem(pool_access.SCRAPER_MAP, 'aps', (FakeScraper, None, None))
    monkeypatch.setenv('HTTPS_PROXY', 'http://ambient.invalid:9999')
    pool.select = Mock()
    browser = pool_access.PoolBrowser(pool, 'aps')
    first, second = sorted(pool.nodes)
    deadline = pool_access.time.monotonic() + 80
    browser._launch(first, deadline)
    browser._launch(first, deadline)
    assert len(scrapers) == 1
    assert scrapers[0].proxy == pool.proxy
    assert scrapers[0].preserve_profile
    assert 'HTTPS_PROXY' not in scrapers[0].browser_launch_options['env']
    browser._launch(second, deadline)
    assert len(scrapers) == 2
    scrapers[0].close.assert_called_once()
    assert first in str(scrapers[0].directory)
    assert second in str(scrapers[1].directory)
    assert scrapers[0].directory != scrapers[1].directory
    browser.close()


def test_process_cleanup_escalates_only_owned_child(pool):
    import subprocess
    child = Mock()
    child.wait.side_effect = [subprocess.TimeoutExpired('mihomo', 5), 0]
    pool.process = child
    pool.__exit__(None, None, None)
    child.terminate.assert_called_once()
    child.kill.assert_called_once()
    assert child.wait.call_count == 2
    assert pool.process is None


def test_port_conflict_never_starts_core(pool, monkeypatch):
    socket_mock = Mock()
    socket_mock.bind.side_effect = OSError()
    context = Mock()
    context.__enter__ = Mock(return_value=socket_mock)
    context.__exit__ = Mock(return_value=False)
    monkeypatch.setattr('sources.proxy_pool.socket.socket', lambda: context)
    process = Mock()
    monkeypatch.setattr('sources.proxy_pool.subprocess.Popen', process)
    with pytest.raises(PoolUnavailable, match='occupied'):
        pool.__enter__()
    process.assert_not_called()


@pytest.mark.parametrize('explicit', [None, {'server': 'http://127.0.0.1:7890'}])
def test_pdf_transport_uses_only_explicit_source_proxy(tmp_path, monkeypatch, explicit):
    from sources.publisher import BasePublisherScraper
    scraper = BasePublisherScraper(tmp_path)
    scraper.context = Mock()
    scraper.context.cookies.return_value = []
    scraper.explicit_proxy = explicit
    session = Mock(headers={}, proxies={})
    response = Mock(status_code=200, content=b'%PDF-1.7 test',
                    headers={'Content-Type': 'application/pdf'}, url='https://example.org/file.pdf')
    session.get.return_value = response
    monkeypatch.setenv('HTTPS_PROXY', 'http://pool.invalid:17890')
    monkeypatch.setattr('sources.publishers.pdf.py_requests.Session', lambda: session)
    assert scraper._http_get_with_cookies(response.url, None, 'test') == response.content
    assert session.trust_env is False
    assert session.proxies == ({'http': explicit['server'], 'https': explicit['server']}
                               if explicit else {})
    assert scraper.last_download_diagnostics['route'] == (
        'requests_proxy' if explicit else 'requests_direct')


def test_node_audit_migration_is_backward_compatible(tmp_path):
    from db.database import DatabaseClient
    database = DatabaseClient(tmp_path / 'test.db')
    database.init_db_papers()
    try:
        database.record_browser_backend_event('C', 'aps', 'test', 'page_fetch',
                                               'camoufox', 'success')
        database.record_browser_backend_event('C', 'aps', 'test', 'page_fetch',
                                               'camoufox', 'success',
                                               node_id='opaque-id', switch_reason='network')
        rows = database.conn.execute(
            'SELECT node_id, switch_reason FROM browser_backend_events ORDER BY id').fetchall()
        assert tuple(rows[0]) == (None, None)
        assert tuple(rows[1]) == ('opaque-id', 'network')
    finally:
        database.close()


def test_readiness_waits_for_nonempty_abstract_and_matching_doi(pool, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(pool_access.time, 'monotonic', lambda: clock[0])
    browser = pool_access.PoolBrowser(pool, 'aps')
    page = Mock(url='about:blank')
    page.goto.return_value = SimpleNamespace(status=200)
    def wait(milliseconds):
        clock[0] += milliseconds / 1000
    page.wait_for_timeout.side_effect = wait
    browser.scraper = SimpleNamespace(page=page, html='', parse_page=Mock(side_effect=[
        SimpleNamespace(doi='10.1103/old', title='Old', abstract='Wrong article'),
        SimpleNamespace(doi='10.1103/new', title='New', abstract=''),
        SimpleNamespace(doi='10.1103/new', title='New', abstract='Ready'),
    ]))
    result = browser._page('https://doi.org/10.1103/new', '10.1103/new', 80)
    assert result.abstract == 'Ready'
    assert clock[0] == 4
    browser.scraper = None


def test_real_attempt_failures_record_one_paper_failure(pool, monkeypatch):
    monkeypatch.setattr(pool_access, 'ProxyPool', lambda *args: pool)
    monkeypatch.setattr(ProxyPool, '__enter__', lambda self: self)
    monkeypatch.setattr(pool_access.time, 'sleep', lambda _: None)
    monkeypatch.setattr(CFG, 'PREFETCH_NON_RESEARCH', False)
    browser = Mock()
    browser.fetch.side_effect = pool_access.PoolPageFailure('challenge')
    monkeypatch.setattr(pool_access, 'PoolBrowser', lambda *args: browser)
    db = Mock()
    pool_access.run_pool_publisher(db, 'aps', [
        {'doi': '10.1103/x', 'page_url': 'https://doi.org/10.1103/x', 'title': ''},
    ], pool.settings)
    db.record_publisher_page_failure.assert_called_once()
    assert db.record_publisher_page_failure.call_args.kwargs['failure_kind'] == 'bot_block'
    browser.close.assert_called_once()


def test_pdf_browser_route_is_independent_of_phase_c_pool(monkeypatch):
    """The retired production pool never contributes a route to E2."""
    from pipeline.access import access_routes
    from pipeline.base import source_proxy

    monkeypatch.setattr(CFG, 'BROWSER_PRIMARY_BACKEND', 'camoufox')
    monkeypatch.setattr(CFG, 'BROWSER_FALLBACK_BACKEND', 'cloakbrowser')
    monkeypatch.setattr(CFG, 'PHASE_C_POOL', {'enabled': True, 'port': 17890})
    monkeypatch.setattr(CFG, 'PUBLISHER_FALLBACK_PROXY_URL', 'http://127.0.0.1:12003')
    monkeypatch.setattr(CFG, 'PUBLISHER_PROXY', {
        'optica': {'server': 'http://127.0.0.1:12003'},
    })
    aps = access_routes('E2', source_proxy('aps'))
    optica = access_routes('E2', source_proxy('optica'))
    assert [route.name for route in aps] == ['direct', 'direct']
    assert [route.name for route in optica] == ['source_proxy', 'source_proxy']
    assert all(
        route.proxy is None or route.proxy['server'] != 'http://127.0.0.1:17890'
        for route in [*aps, *optica]
    )
