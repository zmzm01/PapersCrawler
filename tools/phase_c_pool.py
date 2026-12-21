#!/usr/bin/env python
"""Inspect and diagnose the private Phase C pool without changing papers."""

import argparse
import json
import logging
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from config import CFG, DATA_DIR  # noqa: E402
from pipeline.pool_access import PoolBrowser  # noqa: E402
from sources.proxy_pool import (  # noqa: E402
    PoolUnavailable, ProxyPool, load_nodes, pool_settings,
)


def _result(node, doi, browser, paper=None, error=None):
    result = {'doi': doi, 'node_id': node, 'success': paper is not None}
    if paper is not None:
        result.update(http_status=browser.http_status,
                      abstract_chars=len(paper.abstract or ''))
    else:
        result['error_type'] = type(error).__name__
    return result


def main(argv=None):
    """Run a sanitized pool inspection or bounded DOI diagnostic.

    Parameters
    ----------
    argv : list[str], optional
        Command-line arguments, otherwise read from the process.

    Returns
    -------
    int
        Zero for success, one for failed validation or diagnosis.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['check', 'status', 'diagnose'])
    parser.add_argument('--doi', action='append', default=[],
                        help='APS DOI; up to three, first selects a node')
    parser.add_argument('--max-nodes', type=int, choices=range(1, 4), default=3)
    args = parser.parse_args(argv)
    settings = pool_settings(getattr(CFG, 'PHASE_C_POOL', {}))
    logging.basicConfig(level=logging.WARNING)
    if args.command == 'status':
        path = DATA_DIR / 'phase_c_pool' / 'state.json'
        print(path.read_text() if path.exists() else '{}')
        return 0
    nodes, rejected = load_nodes(settings['node_file'])
    print(json.dumps({'nodes': len(nodes), 'rejected': rejected,
                      'enabled': settings['enabled']}), flush=True)
    if args.command == 'check':
        # Real core validation, but no controller, browser or publisher requests.
        import os
        import subprocess
        import yaml
        from sources.proxy_pool import _private_write

        with tempfile.TemporaryDirectory(prefix='papers-pool-check-') as temporary:
            path = Path(temporary) / 'config.yaml'
            _private_write(path, yaml.safe_dump({
                'proxies': list(nodes.values()), 'rules': ['MATCH,DIRECT'],
                'log-level': 'silent', 'tun': {'enable': False},
            }))
            env = {key: value for key, value in os.environ.items()
                   if key.lower() not in ('http_proxy', 'https_proxy', 'all_proxy',
                                          'no_proxy', 'safe_paths')}
            checked = subprocess.run(
                [settings['mihomo'], '-t', '-d', temporary, '-f', str(path)],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=15,
            )
            print(json.dumps({'mihomo_config_valid': checked.returncode == 0}))
            return int(checked.returncode != 0)
    if (not 1 <= len(args.doi) <= 3
            or any(not doi.startswith('10.1103/') or any(c.isspace() for c in doi)
                   for doi in args.doi)):
        parser.error('diagnose requires one to three APS --doi values')
    root = DATA_DIR / 'phase_c_pool' / 'diagnostics'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    runtime = Path(tempfile.mkdtemp(prefix='run-', dir=root))
    results = []
    success = False
    try:
        with ProxyPool(settings, root=runtime) as pool:
            browser = PoolBrowser(pool, 'aps')
            try:
                for node in sorted(nodes)[:args.max_nodes]:
                    doi = args.doi[0]
                    try:
                        paper = browser.fetch(
                            'https://doi.org/' + doi, doi,
                            max_nodes=1, node_id=node,
                        )
                        results.append(_result(node, doi, browser, paper))
                    except Exception as error:
                        results.append(_result(
                            node, doi, browser, error=error))
                        if isinstance(error, PoolUnavailable):
                            break
                        time.sleep(CFG.PUBLISHER_PAGE_DELAY_MIN)
                        continue
                    success = True
                    for doi in args.doi[1:]:
                        time.sleep(CFG.PUBLISHER_PAGE_DELAY_MIN)
                        try:
                            paper = browser.fetch(
                                'https://doi.org/' + doi, doi,
                                max_nodes=1, node_id=node,
                            )
                            results.append(_result(node, doi, browser, paper))
                        except Exception as error:
                            results.append(_result(
                                node, doi, browser, error=error))
                            success = False
                            break
                    break
            finally:
                browser.close()
                from sources.proxy_pool import _private_write
                _private_write(runtime / 'results.json', json.dumps({
                    'results': results, 'attempts': browser.attempts,
                }, indent=2))
    except PoolUnavailable as error:
        print(json.dumps({'error': str(error)}), flush=True)
    print(json.dumps({
        'results': results, 'artifact': str(runtime / 'results.json'),
    }), flush=True)
    return 0 if success else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        # Never echo a subscription parser, process or credential-bearing URL error.
        print(json.dumps({'error_type': type(error).__name__}), file=sys.stderr)
        raise SystemExit(1) from None
