"""产品路径统一错误码（fail-closed）。"""
from __future__ import annotations


class ProductError(RuntimeError):
    """带机器码的产品错误；调用方按 code 决定终态或阻塞。"""

    def __init__(self, code: str, detail: str = ""):
        self.code = str(code)
        self.detail = str(detail)
        super().__init__(f"{self.code}: {self.detail}" if self.detail
                         else self.code)
