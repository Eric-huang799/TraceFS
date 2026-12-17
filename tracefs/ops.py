"""Shared exception for a user-cancelled long-running operation."""


class OperationCancelled(Exception):
    """The user cancelled a snapshot, deletion, restore or cleanup task."""
