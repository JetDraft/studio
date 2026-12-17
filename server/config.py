import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Config:
    root: Path = ROOT
    data: Path = field(default_factory=lambda: Path(os.environ.get('JETDRAFT_DATA', ROOT / '.data')).resolve())
    host: str = field(default_factory=lambda: os.environ.get('JETDRAFT_HOST', '127.0.0.1'))
    port: int = field(default_factory=lambda: int(os.environ.get('JETDRAFT_PORT', '5210')))
    admin_password: str = field(default_factory=lambda: os.environ.get('JETDRAFT_ADMIN_PASSWORD', ''))
    worker: bool = True
    runtime: dict = field(default_factory=dict)
    manual_only: bool = field(default_factory=lambda: os.environ.get('JETDRAFT_MANUAL_ONLY', '').lower() in ('1', 'true', 'yes', 'on'))
    manual_video_import: bool = field(default_factory=lambda: os.environ.get('JETDRAFT_MANUAL_VIDEO_IMPORT', '').lower() in ('1', 'true', 'yes', 'on'))

    def __post_init__(self):
        runtime_file = os.environ.get('JETDRAFT_CONFIG') or (self.data / 'runtime.json' if (self.data / 'runtime.json').is_file() else None)
        if self.manual_only:
            self.runtime = {}
        elif runtime_file:
            self.runtime = json.loads(Path(runtime_file).read_text(encoding='utf-8-sig'))
        if self.host not in ('127.0.0.1', 'localhost', '::1') and len(self.admin_password) < 12:
            raise ValueError('Для сетевой установки задайте JETDRAFT_ADMIN_PASSWORD длиной от 12 символов.')
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / 'media').mkdir(exist_ok=True)
        (self.data / 'tasks').mkdir(exist_ok=True)

    @property
    def local(self):
        return self.host in ('127.0.0.1', 'localhost', '::1') and not self.admin_password

    @property
    def video_import(self):
        return not self.manual_only or self.manual_video_import

    def require_automation(self):
        if self.manual_only:
            raise HTTPException(403, 'Эта операция недоступна в ручном режиме.')
