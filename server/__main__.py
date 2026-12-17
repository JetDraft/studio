import sys

import uvicorn

from .app import create_app
from .config import Config

config = Config()
# Media subprocesses run in worker threads. Selector handles Windows client disconnects cleanly.
loop = 'asyncio:SelectorEventLoop' if sys.platform == 'win32' else 'auto'
uvicorn.run(create_app(config), host=config.host, port=config.port, log_level='info', access_log=False, loop=loop)
