"""The package's single error type: a readable message, a code and the "uncertain" flag."""


class LynxError(Exception):
    """A failed exchange with LYNX.

    `uncertain` is True when a write may have been applied: read the project again before deciding
    anything, and never resend the same write automatically.
    """

    def __init__(self, message: str, code: str = "failed", uncertain: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.uncertain = uncertain
