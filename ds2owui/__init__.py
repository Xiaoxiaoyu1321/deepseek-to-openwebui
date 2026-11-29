"""DeepSeek → OpenWebUI 聊天记录转换工具。"""

__version__ = "1.0"
__build__ = "20261129"
__author__ = "Xiaoxiaoyu1321"

from .deepseek import Conversation, Export, ExportError, Message, load  # noqa: F401
