class AddressCodecWarning(UserWarning):
    """
    Base class of the warnings issued by AddressCodecJP.

    An answer issued with a warning is still returned; the warning tells how far it can
    be relied on.
    """
