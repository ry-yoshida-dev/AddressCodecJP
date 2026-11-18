from address_codec_jp.errors.address_codec_warning import AddressCodecWarning


class BoundaryUnavailableWarning(AddressCodecWarning):
    """
    The census town boundaries of a municipality could not be added to the cache.

    Answers that only annotate a result with the boundaries, such as the area containing
    a representative point, are returned without that annotation.
    """
