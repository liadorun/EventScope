"""Write local research receipts atomically. Credentials come from the desktop host."""
from common.bridge import write
from ..client import ModelError


def store(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    write(tmp, obj)
    tmp.replace(path)


def enter_key():
    raise ModelError("请在本机配置模型密钥并重新授权。")
