from dataclasses import dataclass

from geo_coordinate import GeoCoordinate, GeodeticCrs

from address_codec_jp.address import AddressCode, AddressLevel
from address_codec_jp.results.address.boundary_check import BoundaryCheck


@dataclass(frozen=True, slots=True)
class AddressLocation:
    """
    Representative point of an address.

    When the registry has no point for the address itself, the point of the nearest
    enclosing area is used, e.g. the block for a residence or the town for a block. An
    oaza without a point of its own, as those divided into chome, is located at the mean
    of the points of its chome and koaza.

    Registry points and census boundaries do not always agree, so the point may lie
    outside the boundary of its own town; ``boundary_check`` tells whether the point was
    checked, and ``enclosing_code`` which enclosing area does contain it.

    Parameters
    ----------
    code : AddressCode
        Code of the requested address.
    located_code : AddressCode
        Code of the area whose representative point is returned. Equal to ``code`` or
        one of its ancestors.
    coordinate : GeoCoordinate
        Representative point of ``located_code``.
    crs : GeodeticCrs
        Datum ``coordinate`` is measured on.
    enclosing_code : AddressCode | None
        Narrowest town, oaza, or municipality enclosing ``located_code`` whose census
        boundary contains ``coordinate``; a ward is checked on its own, not as part of
        its designated city. ``None`` unless ``boundary_check`` is
        ``BoundaryCheck.ENCLOSED``.
    boundary_check : BoundaryCheck
        Whether the point was checked against the census town boundaries, and whether
        it lies inside its municipality.
    """

    code: AddressCode
    located_code: AddressCode
    coordinate: GeoCoordinate
    crs: GeodeticCrs
    enclosing_code: AddressCode | None = None
    boundary_check: BoundaryCheck = BoundaryCheck.UNCHECKED

    def __post_init__(self) -> None:
        """
        Validate that an enclosing code is given exactly when the point is enclosed.

        Raises
        ------
        ValueError
            If ``enclosing_code`` disagrees with ``boundary_check``.
        """
        if (self.enclosing_code is not None) != (self.boundary_check is BoundaryCheck.ENCLOSED):
            raise ValueError(
                "An enclosing code is given exactly when the point is enclosed, got "
                + f"{self.enclosing_code} with {self.boundary_check.name}."
            )

    @property
    def latitude_degrees(self) -> float:
        """
        Latitude of the point.

        Returns
        -------
        float
            Latitude in decimal degrees on ``crs``.
        """
        return float(self.coordinate.latitude.degree.flat[0])

    @property
    def longitude_degrees(self) -> float:
        """
        Longitude of the point.

        Returns
        -------
        float
            Longitude in decimal degrees on ``crs``.
        """
        return float(self.coordinate.longitude.degree.flat[0])

    @property
    def level(self) -> AddressLevel:
        """
        Granularity of the returned point.

        Returns
        -------
        AddressLevel
            Level of ``located_code``.
        """
        return self.located_code.level

    @property
    def is_exact(self) -> bool:
        """
        Tell whether the point stands for the requested address itself.

        Returns
        -------
        bool
            ``True`` when no enclosing area had to be used.
        """
        return self.located_code == self.code
