"""Sample the studio's Babylon.js viewport at fixed film frames and encode both motion inputs."""
import base64
import mimetypes
import os
import shutil
import subprocess
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import unquote, urlsplit

import cv2
import numpy as np

from .config import ROOT
from .media import inspect
from .studio import key


def renderer_available():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ValueError('Установите зависимости из requirements.txt для рендера схемы движения.') from exc
    if not (ROOT / 'dist/motion-stage.html').is_file():
        raise ValueError('Соберите интерфейс студии, чтобы подготовить 3D-движок.')
    if not shutil.which('ffmpeg'):
        raise ValueError('Для сборки схемы движения нужен FFmpeg в PATH.')
    if not chromium():
        with sync_playwright() as runtime:
            if not Path(runtime.chromium.executable_path).is_file():
                raise ValueError('Укажите Chromium в JETDRAFT_CHROMIUM или выполните python -m playwright install chromium.')
    return sync_playwright


def chromium():
    for candidate in (os.environ.get('JETDRAFT_CHROMIUM'), shutil.which('chromium'), shutil.which('google-chrome'),
                      Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Google/Chrome/Application/chrome.exe',
                      Path(os.environ.get('ProgramFiles(x86)', 'C:/Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


def render(media, owner, plan, aspect, seconds, check):
    runtime = renderer_available()
    dist = (ROOT / 'dist').resolve()
    width, height = (480, 854) if aspect == '9:16' else (854, 480)
    count = max(1, round(seconds * 24))
    with ExitStack() as stack:
        pw = stack.enter_context(runtime())
        browser = pw.chromium.launch(executable_path=chromium(), headless=True, args=['--use-angle=swiftshader', '--enable-unsafe-swiftshader'])
        stack.callback(browser.close)
        page = browser.new_page(viewport=dict(width=width, height=height))

        def serve(route):
            url = urlsplit(route.request.url)
            path = (dist / unquote(url.path).lstrip('/')).resolve()
            if url.netloc != 'stage.local' or not path.is_relative_to(dist) or not path.is_file():
                return route.abort()
            mime = 'text/javascript' if path.suffix == '.js' else mimetypes.guess_type(path)[0]
            route.fulfill(path=path, content_type=mime or 'application/octet-stream')

        page.route('**/*', serve)
        page.goto('http://stage.local/motion-stage.html')
        page.wait_for_function('() => !!window.kontrplanStage')
        page.evaluate('([doc,w,h]) => window.kontrplanStage.load(doc,w,h)', [plan, width, height])
        encoders = {}
        for view in ('clay', 'outline'):
            path = media.temporary('.mp4')
            stack.callback(path.unlink, missing_ok=True)
            proc = subprocess.Popen(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'gray',
                '-s', f'{width}x{height}', '-r', '24', '-i', '-', '-an', '-c:v', 'libx264', '-preset', 'veryfast',
                '-crf', '16', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(path)], stdin=subprocess.PIPE)
            def close(process=proc):
                if process.poll() is None:
                    process.kill()
                    process.wait()
                if not process.stdin.closed:
                    process.stdin.close()
            stack.callback(close)
            encoders[view] = (proc, path)
        for n in range(count):
            if n % 8 == 0:
                check()
            encoded = page.evaluate('t => window.kontrplanStage.frame(t,true)', n / max(1, count-1))
            gray = cv2.imdecode(np.frombuffer(base64.b64decode(encoded), np.uint8), cv2.IMREAD_GRAYSCALE)
            if gray is None or gray.shape != (height, width):
                raise ValueError('Движок вернул кадр неверного размера.')
            edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), .65), 13, 34, L2gradient=True)
            ink = cv2.GaussianBlur(cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2, 2))), (3, 3), .48)
            encoders['clay'][0].stdin.write(gray.tobytes())
            encoders['outline'][0].stdin.write((250 - .89 * ink).astype(np.uint8).tobytes())
        result = {}
        for view, (proc, path) in encoders.items():
            proc.stdin.close()
            if proc.wait(timeout=90):
                raise ValueError('FFmpeg не собрал схему движения.')
            info = inspect(path)
            if view == 'clay':
                result['poster'] = key(media.poster(owner, path, check=check))
            file = media.save(owner, path, f'motion-{view}.mp4', 'video/mp4', info)
            result[view] = dict(url=key(file), start=0, duration=count/24, hasAudio=False)
        return result
