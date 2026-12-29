import os
import warnings
from collections.abc import Sequence
from dataclasses import replace
from typing import ClassVar

from geo_coordinate import GeoCoordinate, GeodeticCrs

from address_codec_jp.address import AddressCode, DesignatedCity, LotSystem
from address_codec_jp.database.storage import AreaRepository, PositionRepository, TownRepository
from address_codec_jp.errors import (
    AddressCodecWarning,
    AddressNotFoundError,
    BoundaryFormatError,
    BoundaryUnavailableWarning,
    DatasetNotImportedError,
    RegistryDownloadError,
    TrialDatasetWarning,
)
from address_codec_jp.geocoding.address_locator import AddressLocator
from address_codec_jp.geocoding.area_finder import AreaFinder
from address_codec_jp.geocoding.dataset_supplier import DatasetSupplier
from address_codec_jp.geocoding.enclosing_area_finder import EnclosingAreaFinder
from address_codec_jp.geocoding.nearest_address_finder import NearestAddressFinder
from address_codec_jp.results import AddressArea, AddressLocation, AddressMatch, NearestAddress


class Geocoder:
    """
    Geocoder of address codes and coordinates that adds missing datasets before a lookup.

    Each lookup first asks the supplier for the per-municipality datasets it may need:
    the lots of a code, the lots of the municipalities around a coordinate, or the
    shapes of the municipality of a code or around a coordinate. Without a supplier,
    only the imported datasets are used.

    The registry lists the lot numbers of a Kyoto street direction
    (``Town.is_street_direction``) under its oaza, so a street direction with lot
    numbers is verified, located, and shaped as the same lot numbers of its oaza when
    the registry lists that oaza. Results keep the code they were asked for, and treat
    the oaza's lot as the code itself.

    Parameters
    ----------
    towns : TownRepository
        Imported towns, to find the oaza of a street direction.
    positions : PositionRepository
        Imported points and lot numbers.
    areas : AreaRepository
        Imported area shapes.
    supplier : DatasetSupplier | None
        Provider of missing datasets, or ``None`` to use only what has been imported.
    """

    NEARBY_LOT_MARGIN_METERS: ClassVar[float] = 5000.0
    NEARBY_AREA_RADII_METERS: ClassVar[tuple[float, ...]] = (1000.0, 5000.0)
    _PACKAGE_DIRECTORY: ClassVar[str] = os.path.dirname(os.path.dirname(__file__)) + os.sep

    def __init__(
        self,
        towns: TownRepository,
        positions: PositionRepository,
        areas: AreaRepository,
        supplier: DatasetSupplier | None,
    ) -> None:
        self._towns: TownRepository = towns
        self._positions: PositionRepository = positions
        self._areas: AreaRepository = areas
        self._supplier: DatasetSupplier | None = supplier
        self._street_municipality_codes: set[str] | None = None
        self._locator: AddressLocator = AddressLocator(positions)
        self._nearest_finder: NearestAddressFinder = NearestAddressFinder(positions)
        self._area_finder: AreaFinder = AreaFinder(areas)
        self._enclosing_finder: EnclosingAreaFinder = EnclosingAreaFinder(areas)

    def verify_lot(self, code: AddressCode) -> None:
        """
        Fail unless the lot numbers of a code are registered.

        Codes without lot numbers always pass.

        Parameters
        ----------
        code : AddressCode
            Code to verify.

        Raises
        ------
        AddressNotFoundError
            If no lot of the town is imported or its lot numbers are not registered in
            their numbering system.
        DatasetNotImportedError
            If no block, residence, or parcel master has been imported.
        """
        if not self.is_lot_registered(code):
            raise AddressNotFoundError(f"Lot numbers of {code} are not registered.")

    def is_lot_registered(self, code: AddressCode) -> bool:
        """
        Tell whether the lot numbers of a code are registered in their numbering system.

        Parameters
        ----------
        code : AddressCode
            Code to check.

        Returns
        -------
        bool
            ``True`` when the code has no lot numbers or they are registered.

        Raises
        ------
        AddressNotFoundError
            If no lot of the town is imported.
        DatasetNotImportedError
            If no block, residence, or parcel master has been imported.

        Warns
        -----
        TrialDatasetWarning
            When lot numbers are looked up in the block, residence, or parcel masters.
        """
        code = self._to_lot_owner(code)
        if code.machiaza_id is None or not code.is_lot:
            return True
        self._ensure_lots(code)
        if not self._positions.is_lot_imported:
            raise DatasetNotImportedError(
                "No block, residence, or parcel master has been imported to verify lot numbers."
            )
        if not self._positions.has_lots(code.lg_code, code.machiaza_id):
            raise AddressNotFoundError(
                f"No block, residence, or parcel of {code} has been imported."
            )
        self._warn_trial_dataset()
        return self._positions.contains_lot(code.lg_code, code.machiaza_id, code.lot)

    def select_registered_lot(self, readings: Sequence[AddressMatch]) -> AddressMatch:
        """
        Choose the reading of an address whose lot numbers are registered.

        The numbering system of the first reading is tried before the other one, because
        addresses are often written in the notation of the wrong system, and within a
        system the readings are tried in order.

        Parameters
        ----------
        readings : Sequence[AddressMatch]
            Readings of one address, such as ``AddressReader.list_lot_readings`` gives.

        Returns
        -------
        AddressMatch
            First registered reading in its numbering system, or the first reading when it
            has no lot numbers.

        Raises
        ------
        ValueError
            If no reading is given.
        AddressNotFoundError
            If no lot of the town is imported or no reading is registered.
        DatasetNotImportedError
            If no block, residence, or parcel master has been imported.
        """
        if not readings:
            raise ValueError("At least one reading is required.")
        first_system = readings[0].address.lot.system
        if first_system is None:
            return readings[0]
        for lot_system in (first_system, *(set(LotSystem) - {first_system})):
            for reading in readings:
                candidate = replace(
                    reading,
                    address=replace(
                        reading.address, lot=reading.address.lot.with_system(lot_system)
                    ),
                )
                if self.is_lot_registered(candidate.code):
                    return candidate
        raise AddressNotFoundError(
            f"Lot numbers of {readings[0].code} are not registered in either numbering system."
        )

    def find_lot_area(self, area: AddressCode) -> AddressCode:
        """
        Find the area that holds the lot numbers of addresses within an area.

        Parameters
        ----------
        area : AddressCode
            Area without lot numbers.

        Returns
        -------
        AddressCode
            The oaza of a Kyoto street direction whose oaza the registry lists, and
            ``area`` itself otherwise.
        """
        if area.machiaza_id is None or area.is_lot:
            return area
        oaza = self._find_street_oaza(area.lg_code, area.machiaza_id)
        return area if oaza is None else oaza

    def locate(
        self, code: AddressCode, crs: GeodeticCrs, *, is_boundary_checked: bool = True
    ) -> AddressLocation:
        """
        Find the representative point of a code, adding its lots and town boundaries first.

        The point, published or the mean an ``AddressLocator`` gives an oaza without
        one, is kept as it is and checked against the census boundaries of its
        municipality to find the narrowest enclosing area that contains it. When the
        boundaries cannot be added, the point is returned unchecked with a warning.

        Parameters
        ----------
        code : AddressCode
            Address code to locate.
        crs : GeodeticCrs
            Datum of the returned coordinate.
        is_boundary_checked : bool
            Whether the point is checked. When not, no boundary is added or read.

        Returns
        -------
        AddressLocation
            Point of the code, or of its nearest enclosing area that has one.

        Warns
        -----
        TrialDatasetWarning
            When the point is of a block, residence, or land parcel.
        BoundaryUnavailableWarning
            When the supplier cannot add the town boundaries.
        """
        owner = self._to_lot_owner(code)
        self._ensure_lots(owner)
        if is_boundary_checked:
            self._try_ensure_boundaries(owner)
        location = self._locator.locate(owner, crs)
        if is_boundary_checked:
            location = self._enclosing_finder.check(location)
        if location.located_code.is_lot:
            self._warn_trial_dataset()
        if owner == code:
            return location
        located_code = code if location.located_code == owner else location.located_code
        return replace(location, code=code, located_code=located_code)

    def find_nearest(
        self, coordinate: GeoCoordinate, crs: GeodeticCrs, max_distance_meters: float
    ) -> NearestAddress:
        """
        Find the nearest address, adding the lots of the nearby municipalities first.

        Parameters
        ----------
        coordinate : GeoCoordinate
            Searched coordinate on ``crs``.
        crs : GeodeticCrs
            Datum of ``coordinate`` and of the returned point.
        max_distance_meters : float
            Largest accepted distance to a representative point.

        Returns
        -------
        NearestAddress
            Code, point, and distance of the nearest address.

        Warns
        -----
        TrialDatasetWarning
            When the nearest address is a block, residence, or land parcel.
        """
        if self._supplier is not None and max_distance_meters > 0:
            self._supplier.ensure_lots(
                self.list_nearby_municipalities(coordinate, crs, max_distance_meters)
            )
        nearest = self._nearest_finder.find(coordinate, crs, max_distance_meters)
        if nearest.code.is_lot:
            self._warn_trial_dataset()
        return nearest

    def list_nearby_municipalities(
        self, coordinate: GeoCoordinate, crs: GeodeticCrs, max_distance_meters: float
    ) -> set[str]:
        """
        List the municipalities whose lots ``find_nearest`` may return.

        Parameters
        ----------
        coordinate : GeoCoordinate
            Searched coordinate on ``crs``.
        crs : GeodeticCrs
            Datum of ``coordinate``.
        max_distance_meters : float
            Largest accepted distance to a representative point.

        Returns
        -------
        set[str]
            Local government codes of the municipalities whose town points lie within
            ``max_distance_meters`` plus ``NEARBY_LOT_MARGIN_METERS``.

        Raises
        ------
        ValueError
            If ``max_distance_meters`` is not positive.
        """
        if not max_distance_meters > 0:
            raise ValueError(f"max_distance_meters must be positive, got {max_distance_meters}.")
        return self._nearest_finder.list_nearby_municipalities(
            coordinate, crs, max_distance_meters + self.NEARBY_LOT_MARGIN_METERS
        )

    def has_parcel_shape(self, code: AddressCode) -> bool:
        """
        Tell whether the shape of a code is looked up in the registry maps.

        Parameters
        ----------
        code : AddressCode
            Address code to check.

        Returns
        -------
        bool
            ``True`` for land parcel numbers.
        """
        return self._area_finder.has_parcel_shape(self._to_lot_owner(code))

    def find_area(self, code: AddressCode) -> AddressArea:
        """
        Find the shape of a code, adding the shapes of its municipality first.

        A designated city adds the shapes of all its wards.

        The registry maps are added only when the shape of the code is a land parcel.

        Parameters
        ----------
        code : AddressCode
            Address code to look up.

        Returns
        -------
        AddressArea
            Shape of the code, or of its nearest enclosing area that has one.

        Warns
        -----
        TrialDatasetWarning
            When the shape is of a land parcel.
        """
        requested = code
        code = self._to_lot_owner(code)
        if self._supplier is not None and not AddressCode.is_prefecture_code(code.lg_code):
            lg_codes = (
                [ward.lg_code for ward in self._towns.list_wards(code.lg_code)]
                if DesignatedCity.is_code(code.lg_code)
                else [code.lg_code]
            )
            self._supplier.ensure_areas(
                lg_codes, is_parcel_included=self._area_finder.has_parcel_shape(code)
            )
        area = self._area_finder.find(code)
        if area.located_code.is_lot:
            self._warn_trial_dataset()
        if code == requested:
            return area
        located_code = requested if area.located_code == code else area.located_code
        return replace(area, code=requested, located_code=located_code)

    def find_areas_at(
        self, coordinate: GeoCoordinate, crs: GeodeticCrs, *, is_parcel_included: bool
    ) -> list[AddressArea]:
        """
        Find the shapes that contain a coordinate, adding the nearby shapes first.

        The town boundaries of the municipalities whose town points lie within the first
        of ``NEARBY_AREA_RADII_METERS`` are added first, then within the next radius
        while no town contains the coordinate. Land parcel maps are added only for the
        municipalities of the containing towns.

        Parameters
        ----------
        coordinate : GeoCoordinate
            Coordinate on ``crs``.
        crs : GeodeticCrs
            Datum of ``coordinate``.
        is_parcel_included : bool
            Whether land parcels are listed besides towns.

        Returns
        -------
        list[AddressArea]
            Towns first, then land parcels; empty when no shape contains the coordinate.

        Warns
        -----
        TrialDatasetWarning
            When a land parcel is listed.
        """
        if self._supplier is not None:
            self._ensure_areas_at(
                self._supplier, coordinate, crs, is_parcel_included=is_parcel_included
            )
        areas = self._area_finder.list_at(coordinate, crs, is_parcel_included=is_parcel_included)
        if any(area.code.is_lot for area in areas):
            self._warn_trial_dataset()
        return areas

    @classmethod
    def _warn_trial_dataset(cls) -> None:
        cls._warn(
            TrialDatasetWarning(
                "Blocks, residences, and land parcels are published by the Address Base "
                + "Registry only as a trial; answers below the town may be inaccurate."
            )
        )

    @classmethod
    def _warn(cls, warning: AddressCodecWarning) -> None:
        # Attribute the warning to the first caller outside the package, however deep
        # inside it the warning is issued.
        warnings.warn(warning, skip_file_prefixes=(cls._PACKAGE_DIRECTORY,))

    def _to_lot_owner(self, code: AddressCode) -> AddressCode:
        if code.machiaza_id is None or not code.is_lot:
            return code
        oaza = self._find_street_oaza(code.lg_code, code.machiaza_id)
        if oaza is None:
            return code
        return AddressCode(lg_code=oaza.lg_code, machiaza_id=oaza.machiaza_id, lot=code.lot)

    def _find_street_oaza(self, lg_code: str, machiaza_id: str) -> AddressCode | None:
        if self._street_municipality_codes is None:
            self._street_municipality_codes = self._towns.list_street_municipality_codes()
        if lg_code not in self._street_municipality_codes:
            return None
        town = self._towns.find_town(lg_code, machiaza_id)
        if town is None or not town.is_street_direction:
            return None
        oaza = AddressCode(lg_code=lg_code, machiaza_id=machiaza_id).parent
        if oaza is None or oaza.machiaza_id is None:
            return None
        oaza_town = self._towns.find_town(oaza.lg_code, oaza.machiaza_id)
        if oaza_town is None or not oaza_town.is_registered:
            return None
        return oaza

    def _try_ensure_boundaries(self, code: AddressCode) -> None:
        if self._supplier is None or AddressCode.is_prefecture_code(code.lg_code):
            return
        try:
            self._supplier.ensure_areas([code.lg_code], is_parcel_included=False)
        except (RegistryDownloadError, BoundaryFormatError) as error:
            # The boundaries only annotate the point, which is returned unchecked.
            self._warn(
                BoundaryUnavailableWarning(
                    f"The town boundaries of {code.lg_code} could not be added, so the "
                    + f"point is returned unchecked: {error}"
                )
            )

    def _ensure_lots(self, code: AddressCode) -> None:
        if self._supplier is not None:
            # Called for areas without lots too, as a cache then refuses a replaced database.
            self._supplier.ensure_lots([code.lg_code] if code.is_lot else [])

    def _ensure_areas_at(
        self,
        supplier: DatasetSupplier,
        coordinate: GeoCoordinate,
        crs: GeodeticCrs,
        *,
        is_parcel_included: bool,
    ) -> None:
        towns: list[AddressArea] = []
        for radius_meters in self.NEARBY_AREA_RADII_METERS:
            supplier.ensure_areas(
                self._nearest_finder.list_nearby_municipalities(coordinate, crs, radius_meters),
                is_parcel_included=False,
            )
            if self._areas.is_area_imported:
                towns = self._area_finder.list_at(coordinate, crs, is_parcel_included=False)
            if towns:
                break
        if is_parcel_included:
            supplier.ensure_areas({town.code.lg_code for town in towns}, is_parcel_included=True)
