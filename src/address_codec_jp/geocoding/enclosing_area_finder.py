from dataclasses import replace
from typing import ClassVar

from geo_coordinate import GeodeticCrs

from address_codec_jp.address import AddressCode, AddressLevel, DesignatedCity
from address_codec_jp.database.storage import AreaRepository
from address_codec_jp.geocoding.datum_converter import DatumConverter
from address_codec_jp.results import AddressLocation, BoundaryCheck


class EnclosingAreaFinder:
    """
    Finder of the enclosing areas of an address whose census boundaries contain its point.

    Registry points and census boundaries are published separately and do not always
    agree, e.g. the parcels of a town may lie inside the boundary of a neighboring
    town. The enclosing areas of a code are its town, oaza, and municipality. Only the
    boundaries of that municipality are consulted, so the answer does not depend on
    which neighbors are imported; a ward is therefore checked on its own rather than as
    part of its designated city, and prefectures have no boundary.

    Parameters
    ----------
    areas : AreaRepository
        Imported area shapes.
    """

    _SEARCH_DATUM: ClassVar[GeodeticCrs] = GeodeticCrs.JGD2011
    _CHECKED_LEVELS: ClassVar[frozenset[AddressLevel]] = frozenset(
        {AddressLevel.TOWN, AddressLevel.MUNICIPALITY}
    )

    def __init__(self, areas: AreaRepository) -> None:
        self._areas: AreaRepository = areas
        self._converter: DatumConverter = DatumConverter()

    def check(self, location: AddressLocation) -> AddressLocation:
        """
        Check the point of a location against the census boundaries of its municipality.

        Parameters
        ----------
        location : AddressLocation
            Location whose ``located_code`` and its enclosing areas are checked, the code
            itself included when it is a town or a municipality.

        Returns
        -------
        AddressLocation
            ``location`` with ``boundary_check`` and, when enclosed, the narrowest town,
            oaza, or municipality containing the point as ``enclosing_code``.

        Raises
        ------
        RuntimeError
            If the datum of ``location`` cannot be transformed.
        """
        code = location.located_code
        if (
            AddressCode.is_prefecture_code(code.lg_code)
            or DesignatedCity.is_code(code.lg_code)
            or not self._areas.has_census_areas(code.lg_code)
        ):
            return replace(location, enclosing_code=None, boundary_check=BoundaryCheck.UNCHECKED)
        enclosing_code = self._find_enclosing(code, location)
        if enclosing_code is None:
            return replace(location, enclosing_code=None, boundary_check=BoundaryCheck.OUTSIDE)
        return replace(
            location, enclosing_code=enclosing_code, boundary_check=BoundaryCheck.ENCLOSED
        )

    def _find_enclosing(self, code: AddressCode, location: AddressLocation) -> AddressCode | None:
        searched = self._converter.transform(location.coordinate, location.crs, self._SEARCH_DATUM)
        areas = self._areas.list_census_areas_containing(
            code.lg_code,
            float(searched.longitude.degree.flat[0]),
            float(searched.latitude.degree.flat[0]),
        )
        if not areas:
            return None
        containing: set[AddressCode] = {AddressCode(lg_code=code.lg_code)}
        for area in areas:
            for town in area.towns:
                containing.update(town.lineage())
        return next(
            (
                candidate
                for candidate in code.lineage()
                if candidate.level in self._CHECKED_LEVELS
                and candidate.lg_code == code.lg_code
                and candidate in containing
            ),
            None,
        )
