"""Check mobile menus and page widths on locally rendered role fixtures."""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sys
from threading import Thread
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

root = Path(sys.argv[1]).resolve()
assets = Path('static').resolve()

class LocalPages(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        url = urlsplit(path).path
        folder = assets if url.startswith('/static/') else root
        file = (folder / url.removeprefix('/static/').lstrip('/')).resolve()
        return str(file) if file.is_relative_to(folder) and file.is_file() else str(root / 'missing')

    def end_headers(self):
        self.send_header('Content-Security-Policy', "default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:")
        self.send_header('Cache-Control', 'max-age=3600')
        super().end_headers()

    def log_message(self, *args):
        pass

server = ThreadingHTTPServer(('127.0.0.1',0),LocalPages)
Thread(target=server.serve_forever,daemon=True).start()
failures = []
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=shutil.which('chromium'))
    page = browser.new_page(is_mobile=True,has_touch=True,locale='fr-FR',reduced_motion='reduce')
    manifests = sorted(root.glob('*.json'))
    if not manifests:
        raise RuntimeError('No rendered pages')
    for manifest in manifests:
        role = manifest.stem
        cases = json.loads(manifest.read_text())
        if not cases:
            failures.append((role,'no pages'))
        for index,(file,url) in enumerate(cases):
            if '--quick' in sys.argv and index and not any(key in url for key in ('desps','zktime','admitted-students','create-account')):
                continue
            page.set_viewport_size({'width':320,'height':780})
            page.goto(f'http://127.0.0.1:{server.server_port}/{file}')
            if not index and role != 'subscriber':
                toggle = page.locator('#sidebar-toggle,.saas-mobile-btn').first
                try:
                    toggle.click(timeout=2000)
                    page.wait_for_selector('[aria-controls="schoolNavigation"][aria-expanded="true"],.saas-sidebar.open',timeout=1500)
                    page.keyboard.press('Escape')
                except Exception as exc:
                    failures.append((role,url,'menu',type(exc).__name__))
            for width in (320,390,768):
                if width != 320:
                    page.set_viewport_size({'width':width,'height':820})
                excess = page.evaluate('''() => {
                    if (innerWidth > 768) return ['viewport'];
                    const controls = [...document.querySelectorAll('main button,main .btn')];
                    const clipped = controls.filter(e=>e.clientWidth && e.scrollWidth > e.clientWidth+4)
                       .map(e=>e.innerText.trim().slice(0,35));
                    return [document.documentElement.scrollWidth-innerWidth,...clipped.slice(0,2)];
                }''')
                if any(excess):
                    failures.append((role,url,width,excess))
        print(role,len(failures),flush=True)
        (root/'failures.log').write_text(json.dumps(failures,ensure_ascii=False))
    browser.close()
server.shutdown()
sys.exit(bool(failures))
