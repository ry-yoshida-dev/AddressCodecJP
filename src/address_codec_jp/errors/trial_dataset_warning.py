from address_codec_jp.errors.address_codec_warning import AddressCodecWarning


class TrialDatasetWarning(AddressCodecWarning):
    """
    An answer relies on data below the town that the Address Base Registry has not developed.

    The registry develops prefectures, municipalities, and towns, but publishes blocks,
    residences, and land parcels, with their points, only as a trial; the registry maps
    of land parcels come from the Ministry of Justice. Such data is often right but can
    be missing or misplaced, so the answer is returned with this warning.
    """
