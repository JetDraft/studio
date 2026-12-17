"""Review the staged tree without printing secrets. Run from the repository root."""
import hashlib
import json
from pathlib import PurePosixPath
import re
import subprocess
import sys


def git(*args):
    return subprocess.check_output(['git', *args])


tree = git('ls-files', '-s', '-z').decode('utf-8').split('\0')
allowed = re.compile(
    r'(?:\.gitignore|\.gitattributes|\.prettierrc\.json|LICENSE|NOTICE|[A-Z_]+\.md|'
    r'index\.html|motion-stage\.html|tsconfig\.json|package(?:-lock)?\.json|vite\.config\.ts|requirements\.(?:in|txt)|'
    r'src/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+\.(?:tsx?|css|json)|'
    r'server/(?:analysis/)?[A-Za-z0-9_]+\.py|server/style_prompts\.json|'
    r'server/analysis/(?:YUNET|TransNetV2)-LICENSE\.txt|server/analysis/face_detection_yunet_2023mar\.onnx|'
    r'public/mark\.svg|test/[A-Za-z0-9_.-]+\.(?:mjs|py)|scripts/[A-Za-z0-9_.-]+\.(?:py|mjs)|'
    r'docs/jetdraft-banner\.webp|docs/live-demo\.svg|docs/[A-Za-z0-9_-]+\.md|\.github/(?:ISSUE_TEMPLATE/|workflows/)?[A-Za-z0-9_.-]+\.(?:md|yml))'
)
forbidden = {
    'private key': rb'-----BEGIN (?:RSA |OPENSSH |EC |DSA |ENCRYPTED )?PRIVATE KEY-----',
    'token': rb'(?:github_pat_|gh[pousr]_|sk-(?:proj-|ant-)?|xox[baprs]-|AKIA)[A-Za-z0-9_-]{16,}',
    'credential URL': rb'https?://[^/\s:@]+:[^@\s/]+@',
    'home path': rb'(?i)(?:[a-z]:[\\/]+(?:Users|Projects)[\\/]+|/(?:Users|home)/[a-z\d_-]+/)',
    'private data path': rb'(?i)(?:^|[\\/])(?:\.private|backups|\.aws|\.ssh)[\\/]',
}
failed = []
checked = set()
for row in filter(None,tree):
    meta, name = row.split('\t',1)
    mode, oid, stage = meta.split()
    if not allowed.fullmatch(name) or mode not in ('100644','100755') or stage!='0' or '..' in PurePosixPath(name).parts:
        failed.append((name, 'review path or file type'))
        continue
    checked.add(name)
    body = git('cat-file','blob',oid)
    if name == 'docs/jetdraft-banner.webp':
        if hashlib.sha256(body).hexdigest() != '3c75385d33cd247a58cc966249162f5a229cddca59fe29b804a68d41620e10a7':
            failed.append((name, 'unexpected README artwork'))
        continue
    if name.endswith('.onnx'):
        if hashlib.sha256(body).hexdigest()!='8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4':
            failed.append((name,'unexpected binary'))
        continue
    if b'\0' in body or len(body)>1_500_000:
        failed.append((name,'binary or large file'))
    body.decode('utf-8')
    for reason, pattern in forbidden.items():
        if re.search(pattern,body):
            failed.append((name, reason))
    if name == 'package-lock.json':
        for entry in json.loads(body)['packages'].values():
            url=entry.get('resolved')
            if url and (not url.startswith('https://registry.npmjs.org/') or not entry.get('integrity')):
                failed.append((name,'review dependency origin or integrity'))
for name in ('LICENSE','NOTICE','THIRD_PARTY.md','INSTALL.md','README.md','SECURITY.md',
             'server/analysis/YUNET-LICENSE.txt','requirements.txt','package-lock.json'):
    if name not in checked:
        failed.append((name,'missing'))
if failed:
    for file, issue in failed:
        print(file,issue)
    sys.exit(1)
print('Reviewed',len(checked),'tracked files. Also run a dedicated secret scanner before release.')
