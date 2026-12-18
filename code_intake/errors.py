"""利用者にそのまま見せるエラー。"""


class IntakeError(Exception):
    """処理を続けられない理由を日本語で持つ。code は画面側の分岐に使う。"""

    def __init__(self, message: str, code: str = "error", detail=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.detail = detail
