"""Preview unpublished folder bundles via Playwright route interception, using fixtures."""
import sys, os, runpy
from urllib.parse import urlsplit
from pathlib import Path
import check

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build
import folders


def setup():
    original = check.page_for
    local = {}
    for name in build.EXPECTED:
        if name.endswith('.js'):
            local[name] = folders.render_js(name, (build.CHUNKS/name).read_text('utf-8'))

    def preview(*args, **kwargs):
        ctx, p, errors, missing = original(*args, **kwargs)
        def substitute(route):
            name = urlsplit(route.request.url).path.rsplit('/',1)[-1]
            if name in local:
                return route.fulfill(body=local[name], content_type='application/javascript; charset=utf-8')
            if name.endswith('.css') and (build.CHUNKS/name).is_file() and (build.CHUNKS/name).read_bytes().startswith(build.SOURCE.read_bytes()):
                return route.fulfill(body=build.SOURCE.read_bytes()+b'\n'+(ROOT/'theme.css').read_bytes(), content_type='text/css; charset=utf-8')
            return route.fallback()
        ctx.route(check.BASE+'/_next/static/chunks/*', substitute)
        p.on('pageerror', lambda e: print('Browser:',str(e)[:180],flush=True))
        return ctx,p,errors,missing
    check.page_for = preview

if __name__=='__main__':
    setup()
    test = sys.argv.pop(1)
    assert test in ('folders_test','interaction','folder_views')
    runpy.run_module(test,run_name='__main__')
