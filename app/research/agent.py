"""Requests must use the model selected and authorized by the local host."""
from common.bridge import require


def analyze(request, *, session=None, research=None):
    """Single request.v1 entry. Explicit historical adapters retain their original limits."""
    if research is not None:
        require(session is None, "一次只能使用一个分析入口")
        return research(request)
    if session is not None:
        from .model import model_report
        return model_report(request, session)
    raise ValueError("请先选择本地演示或显式授权研究。")
