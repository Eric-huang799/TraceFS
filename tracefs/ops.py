"""Shared exception for a user-cancelled long-running operation."""


class OperationCancelled(Exception):
    """The user cancelled a snapshot, deletion, restore or cleanup task.

    ``partial`` carries a committed result (for example a deleted snapshot whose
    remaining objects were not all removed) so callers can report and refresh
    accurately without treating a cancelled operation as a success.
    """

    def __init__(self, partial=None):
        super().__init__("已取消")
        self.partial = partial
