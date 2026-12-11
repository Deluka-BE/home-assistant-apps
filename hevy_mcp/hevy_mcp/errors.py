class HevyError(Exception):
    """A safe, user-facing error; never include request headers or credentials."""


class SchemaError(HevyError):
    pass


class SyncBlocked(HevyError):
    pass
