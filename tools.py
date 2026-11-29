#!/usr/bin/env python3
"""DeepSeek 导出 → OpenWebUI 导入格式转换工具（入口脚本）。

示例：
    ./tools.py -i deepseek_data-2026-11-29.zip output.json
"""

import sys

from ds2owui.cli import main

if __name__ == "__main__":
    sys.exit(main())
