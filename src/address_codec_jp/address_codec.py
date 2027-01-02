from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from types import TracebackType
from typing import ClassVar, Self

from geo_coordinate import GeoCoordinate, GeodeticCrs

from address_codec_jp.address import Address, AddressCode
from address_codec_jp.database.cache import DatabaseCache
from address_codec_jp.database.storage import (
    AddressDatabase,
    AddressResolver,
    AreaImport,
    DatasetImport,
)
from address_codec_jp.geocoding import Geocoder
from address_codec_jp.results import (
    AddressArea,
    AddressLocation,
    AddressMatch,
    GroupMatch,
    NearestAddress,
)
from address_codec_jp.text.formatting import AddressFormat, AddressFormatter
from address_codec_jp.text.matching import AddressReader


class AddressCodec:
    """
    Converter between free-form Japanese addresses, address codes, and coordinates.

    A codec only reads its database; use ``RegistryImporter`` to import registry
    datasets. Text is read by ``AddressReader``, codes are resolved by
    ``AddressResolver``, and points and shapes are found by ``Geocoder``, which adds
    the datasets of a municipality from ``cache`` before they are needed. Matching
    indexes are built from the database on first use, so create the codec after
    importing. A codec must be used only in the thread that opened it.

    Parameters
    ----------
    database : AddressDatabase
        Database with an imported town master. It is closed by ``close``.
    cache : DatabaseCache | None
        Cache that holds ``database`` and adds the points and shapes of a municipality
        before they are needed, or ``None`` to use only what has been imported.

    Examples
    --------
    >>> with AddressCodec.open() as codec:  # doctest: +SKIP
    ...     code = codec.encode("東京都千代田区丸の内１丁目２番３号")
    ...     codec.decode(code)
    '東京都千代田区丸の内1丁目2番3号'
    """

    DEFAULT_FORMAT: ClassVar[AddressFormat] = AddressFormat()
    DEFAULT_MAX_DISTANCE_METERS: ClassVar[float] = 1000.0

    def __init__(self, database: AddressDatabase, cache: DatabaseCache | None = None) -> None:
        self._database: AddressDatabase = database
        self._reader: AddressReader = AddressReader(database.towns)
        self._resolver: AddressResolver = AddressResolver(database.towns)
        self._formatter: AddressFormatter = AddressFormatter()
        self._geocoder: Geocoder = Geocoder(
            database.towns, database.positions, database.areas, cache
        )

    @classmethod
    def open(
        cls, database_path: Path | str | None = None, *, cache: DatabaseCache | None = None
    ) -> Self:
        """
        Open a codec on a database in read-only mode.

        Without arguments, the codec uses ``DatabaseCache.default()``, which is built on
        first use and extended with the points and shapes of each municipality looked up.
        Pass a configured ``cache`` to choose its directory, forbid downloads on use, or
        refresh it after an age.

        Parameters
        ----------
        database_path : Path | str | None
            SQLite file created by ``RegistryImporter``, used as it is, or ``None`` for a
            cache.
        cache : DatabaseCache | None
            Cache to use, or ``None`` for ``DatabaseCache.default()``.

        Returns
        -------
        Self
            Codec bound to the database.

        Raises
        ------
        ValueError
            If both ``database_path`` and ``cache`` are given.
        FileNotFoundError
            If the database file does not exist.
        UnsupportedDatabaseError
            If the file is not a database of this version of the library.
        DatasetNotImportedError
            If the cache has not been built and downloads are not allowed.
        RegistryDownloadError
            If the cache has to be built and a registry file cannot be downloaded.
        """
        if database_path is not None:
            if cache is not None:
                raise ValueError("Give either database_path or cache, not both.")
            return cls(AddressDatabase.open_read_only(database_path))
        selected_cache = DatabaseCache.default() if cache is None else cache
        return cls(selected_cache.open_database(), selected_cache)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying database."""
        self._database.close()

    def list_imports(self) -> list[DatasetImport]:
        """
        List the registry files imported into the database.

        Returns
        -------
        list[DatasetImport]
            Imports from the oldest to the newest, with file names and SHA-256 digests
            that identify the registry release.
        """
        return self._database.imports.list_all()

    def list_area_imports(self) -> list[AreaImport]:
        """
        List the census boundary and registry map files imported into the database.

        Returns
        -------
        list[AreaImport]
            Imports from the oldest to the newest, with the numbers of stored and
            unmatched shapes.
        """
        return self._database.areas.list_imports()

    def match(
        self,
        address: str,
        *,
        is_lot_verified: bool = False,
        within: AddressCode | str | None = None,
        is_partial_match_allowed: bool = False,
    ) -> AddressMatch:
        """
        Interpret a free-form address.

        Parameters
        ----------
        address : str
            Address in any common notation.
        is_lot_verified : bool
            Whether lot numbers must be registered in the imported block, residence, or
            parcel masters. Without verification, any lot numbers are accepted, in the
            numbering system of their town (or of their notation where the town uses
            both). With verification, the other numbering system is tried when the
            numbers are not registered in that one, and a number after the lot numbers
            (the ``4`` of ``2-3-4``) is read as a third lot number when that is
            registered.
        within : AddressCode | str | None
            Prefecture, municipality, or town code the address must lie in, such as
            ``340006`` to read ``府中市`` as 広島県府中市, or ``None`` to search everywhere.
            Lot numbers written with a Kyoto street direction belong to its oaza, so
            they lie within the street direction when they lie within its oaza.
        is_partial_match_allowed : bool
            Whether an address whose town is not found matches its municipality or
            prefecture, with the unread text as the remainder (``萩市麻生`` gives 萩市
            and ``麻生``), instead of raising ``AddressNotFoundError``.

        Returns
        -------
        AddressMatch
            Matched address, unparsed remainder, and how loosely names were compared.
            The address may end at the prefecture, municipality, oaza, or chome. A
            leading postal code decides between equally good readings.

        Raises
        ------
        ValueError
            If the address is blank or only a postal code, a lot number exceeds
            ``LotNumber.MAX_NUMBER``, or ``within`` is malformed or has lot numbers.
        AddressNotFoundError
            If the address does not match a registered area within ``within``. With
            verification, also if no lot of the town is imported or its lot numbers are
            not registered.
        AmbiguousAddressError
            If the address fits several areas or lot numbers equally well.
        DatasetNotImportedError
            If the database contains no towns, or lot numbers are to be verified before
            any block, residence, or parcel master has been imported.
        RegistryDownloadError
            If the lots of the area have to be added to ``cache`` and a registry file
            cannot be downloaded.

        Warns
        -----
        TrialDatasetWarning
            When lot numbers are verified against the block, residence, or parcel masters.
        """
        area = self._parse_area(within)
        address_match = self._reader.match(
            address,
            area,
            lot_within=None if area is None else self._geocoder.find_lot_area(area),
            is_partial_match_allowed=is_partial_match_allowed,
        )
        return self._verify(address_match) if is_lot_verified else address_match

    def _verify(self, address_match: AddressMatch) -> AddressMatch:
        return self._geocoder.select_registered_lot(self._reader.list_lot_readings(address_match))

    @staticmethod
    def _parse_code(code: AddressCode | str) -> AddressCode:
        return code if isinstance(code, AddressCode) else AddressCode.parse(code)

    @classmethod
    def _parse_area(cls, within: AddressCode | str | None) -> AddressCode | None:
        if within is None:
            return None
        area = cls._parse_code(within)
        if area.lot.numbers:
            raise ValueError(f"The area to search must not have lot numbers, got {area}.")
        return area

    def match_group(self, addresses: Sequence[str], *, is_lot_verified: bool = False) -> GroupMatch:
        """
        Interpret addresses that all lie in one common area.

        Addresses ambiguous on their own are decided by the narrowest prefecture,
        municipality, or town that every address can lie in. The group fails as a whole
        when any address cannot be decided.

        Each address raises what ``match`` would raise for it.

        Parameters
        ----------
        addresses : Sequence[str]
            Addresses in any common notation.
        is_lot_verified : bool
            Whether lot numbers must be registered, as in ``match``.

        Returns
        -------
        GroupMatch
            Common area and the match of each address within it, in input order.

        Raises
        ------
        TypeError
            If ``addresses`` is a single string instead of a sequence of addresses.
        ValueError
            If no address is given.
        AddressNotFoundError
            If no area encloses every address.
        AmbiguousAddressError
            If the narrowest common area is not unique.

        Examples
        --------
        >>> with AddressCodec.open() as codec:  # doctest: +SKIP
        ...     group = codec.match_group(["千代田区丸の内1-1", "府中市"])
        ...     str(group.area), [str(item.code) for item in group.matches]
        ('130001', ['131016-0011001-1', '132063'])
        """
        group_match = self._reader.match_group(addresses)
        if not is_lot_verified:
            return group_match
        return replace(group_match, matches=[self._verify(item) for item in group_match.matches])

    def verify_lot(self, code: AddressCode) -> None:
        """
        Fail unless the lot numbers of a code are registered.

        Codes without lot numbers always pass, as in ``match`` with verification.

        Raises
        ------
        AddressNotFoundError
            If no lot of the town is imported or its lot numbers are not registered.
        DatasetNotImportedError
            If no block, residence, or parcel master has been imported.
        RegistryDownloadError
            If the lots of the area have to be added to ``cache`` and a registry file
            cannot be downloaded.

        Warns
        -----
        TrialDatasetWarning
            When lot numbers are looked up in the block, residence, or parcel masters.
        """
        self._geocoder.verify_lot(code)

    def encode(
        self,
        address: str,
        *,
        is_lot_verified: bool = False,
        within: AddressCode | str | None = None,
        is_partial_match_allowed: bool = False,
    ) -> AddressCode:
        """
        Convert an address to its address code.

        The code of ``match``; the parameters and errors are those of ``match``.

        Returns
        -------
        AddressCode
            Code of the address at the most specific level it contains.
            Building names and room numbers are not encoded.
        """
        return self.match(
            address,
            is_lot_verified=is_lot_verified,
            within=within,
            is_partial_match_allowed=is_partial_match_allowed,
        ).code

    def resolve(self, code: AddressCode | str) -> Address:
        """
        Look up the registered areas of an address code.

        An oaza registered only by its chome or koaza, at which ``locate`` may place an
        address of theirs, is described from them with ``is_registered`` ``False``.

        Returns
        -------
        Address
            Prefecture, municipality, town, and lot numbers of the code.

        Raises
        ------
        ValueError
            If a string code is malformed, or lot numbers are attached to an oaza that
            takes them only under a chome.
        AddressNotFoundError
            If the area of the code is not registered.
        """
        return self._resolver.resolve(self._parse_code(code))

    def list_children(self, code: AddressCode | str) -> list[Address]:
        """
        List the registered areas directly under an area.

        The children are the areas whose ``AddressCode.parent`` is the code: the
        municipalities of a prefecture, with a designated city in place of its wards; the
        wards of a designated city; the oaza of a municipality, together with the chome
        and koaza whose oaza is not registered; and the chome and koaza of an oaza. Lot
        numbers are not listed.

        Returns
        -------
        list[Address]
            Child areas ordered by code. Empty for a chome or koaza.

        Raises
        ------
        ValueError
            If a string code is malformed or the code has lot numbers.
        AddressNotFoundError
            If the area of the code is not registered.

        Examples
        --------
        >>> with AddressCodec.open() as codec:  # doctest: +SKIP
        ...     [codec.decode(child.code) for child in codec.list_children("131016-0011000")]
        ['東京都千代田区丸の内1丁目', '東京都千代田区丸の内2丁目', '東京都千代田区丸の内3丁目']
        """
        return self._resolver.list_children(self._parse_code(code))

    def decode(
        self, code: AddressCode | str, address_format: AddressFormat = DEFAULT_FORMAT
    ) -> str:
        """
        Convert an address code to address text.

        Returns
        -------
        str
            Formatted address.

        Raises
        ------
        ValueError
            If a string code is malformed, or lot numbers are attached to an oaza that
            takes them only under a chome.
        AddressNotFoundError
            If the area of the code is not registered.
        ReadingNotFoundError
            If katakana is requested and the registry has no reading of a name.
        """
        return self._formatter.format(self.resolve(code), address_format)

    def list_by_postal_code(self, postal_code: str) -> list[Address]:
        """
        List the towns registered with a postal code.

        Parameters
        ----------
        postal_code : str
            Postal code such as ``100-0005``, ``〒1000005``, or with full-width digits.

        Returns
        -------
        list[Address]
            Town-level addresses ordered by code. Empty when no town has the postal code;
            the registry gives postal codes for only part of the towns.

        Raises
        ------
        ValueError
            If the text is not a postal code.
        """
        return self._resolver.list_by_postal_code(self._reader.parse_postal_code(postal_code))

    def list_by_name(self, name: str, *, within: AddressCode | str | None = None) -> list[Address]:
        """
        List every registered area that bears a name.

        Unlike ``match``, which settles on one area and rejects a name shared by several,
        this lists all of them: the prefecture, municipalities, oaza, and koaza whose
        whole name is ``name``. Notation variants such as ``ヶ``/``ケ``/``が`` and a leading
        ``大字``/``字`` are ignored, but parts of names are not searched. The city of a
        designated city is listed as the city itself, and a ward written alone as every
        ward of that name. A prefecture or municipality written before an oaza or koaza
        (``府中市宮町``) narrows it down, as does ``within``. An oaza is listed as its
        oaza-level town, or as its chome and koaza when the oaza itself is not
        registered.

        Parameters
        ----------
        name : str
            Name of an area, optionally after the prefecture or municipality.
        within : AddressCode | str | None
            Prefecture, municipality, or town code the areas must lie in, or ``None`` to
            search everywhere.

        Returns
        -------
        list[Address]
            Areas ordered by code. Empty when no area bears the name.

        Raises
        ------
        ValueError
            If the name is blank, or ``within`` is malformed or has lot numbers.
        DatasetNotImportedError
            If the database contains no towns.

        Examples
        --------
        >>> with AddressCodec.open() as codec:  # doctest: +SKIP
        ...     [codec.decode(area.code) for area in codec.list_by_name("府中市")]
        ['東京都府中市', '広島県府中市']
        """
        return self._reader.search_names(name, self._parse_area(within))

    def locate(
        self,
        address: str,
        crs: GeodeticCrs = GeodeticCrs.JGD2011,
        *,
        is_lot_verified: bool = False,
        within: AddressCode | str | None = None,
        is_partial_match_allowed: bool = False,
        is_boundary_checked: bool = True,
    ) -> AddressLocation:
        """
        Find the representative point of a free-form address.

        ``locate_code`` of the code of ``match``; the other parameters and the errors are
        those of the two. Without verification, unregistered lot numbers fall back to
        the point of their town.

        Parameters
        ----------
        crs : GeodeticCrs
            Datum of the returned coordinate.

        Returns
        -------
        AddressLocation
            Point of the address, or of its nearest enclosing area when the registry has
            no point for the address itself.
        """
        return self.locate_code(
            self.encode(
                address,
                is_lot_verified=is_lot_verified,
                within=within,
                is_partial_match_allowed=is_partial_match_allowed,
            ),
            crs,
            is_boundary_checked=is_boundary_checked,
        )

    def locate_code(
        self,
        code: AddressCode | str,
        crs: GeodeticCrs = GeodeticCrs.JGD2011,
        *,
        is_boundary_checked: bool = True,
    ) -> AddressLocation:
        """
        Find the representative point of an address code.

        An oaza without a published point, as those divided into chome, is located at the
        mean of the points of its chome and koaza. Any other point is kept as published.
        The point is checked against the census town boundaries of its municipality:
        ``AddressLocation.boundary_check`` tells whether it was checked and lies inside
        the municipality, and ``enclosing_code`` names the narrowest enclosing area that
        contains it. With a ``cache``, the lots and the
        town boundaries of the municipality are added first; when the boundaries cannot
        be downloaded, the point is returned unchecked with a warning.

        Parameters
        ----------
        code : AddressCode | str
            Address code or its string form.
        crs : GeodeticCrs
            Datum of the returned coordinate.
        is_boundary_checked : bool
            Whether the point is checked against the town boundaries. When not, the point
            is the same but unchecked, and no boundary is downloaded; use it when only the
            point is needed.

        Returns
        -------
        AddressLocation
            Point of the code, or of its nearest enclosing area when the registry has no
            point for the code itself.

        Raises
        ------
        ValueError
            If a string code is malformed.
        PositionNotFoundError
            If neither the code nor any enclosing area has an imported point.
        DatasetNotImportedError
            If no position has been imported.
        RuntimeError
            If the published datum cannot be transformed to ``crs``.
        RegistryDownloadError
            If the lots of the area have to be added to ``cache`` and a registry file
            cannot be downloaded.

        Warns
        -----
        TrialDatasetWarning
            When the point is of a block, residence, or land parcel.
        BoundaryUnavailableWarning
            When the town boundaries have to be added to ``cache`` and cannot be.
        """
        return self._geocoder.locate(
            self._parse_code(code), crs, is_boundary_checked=is_boundary_checked
        )

    def find_nearest(
        self,
        coordinate: GeoCoordinate,
        crs: GeodeticCrs = GeodeticCrs.JGD2011,
        max_distance_meters: float = DEFAULT_MAX_DISTANCE_METERS,
    ) -> NearestAddress:
        """
        Find the address whose representative point is nearest to a coordinate.

        Blocks, residences, and parcels are preferred; the nearest town is returned only
        when no lot point is within ``max_distance_meters``. With a ``cache``, the lots
        of the municipalities whose town points lie within ``max_distance_meters`` plus
        ``Geocoder.NEARBY_LOT_MARGIN_METERS`` are added first.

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

        Raises
        ------
        ValueError
            If ``max_distance_meters`` is not positive.
        PositionNotFoundError
            If no imported point is within ``max_distance_meters``.
        DatasetNotImportedError
            If no position has been imported.
        RuntimeError
            If ``crs`` cannot be transformed.
        RegistryDownloadError
            If the lots of the area have to be added to ``cache`` and a registry file
            cannot be downloaded.

        Warns
        -----
        TrialDatasetWarning
            When the nearest address is a block, residence, or land parcel.
        """
        return self._geocoder.find_nearest(coordinate, crs, max_distance_meters)

    def list_nearby_municipalities(
        self,
        coordinate: GeoCoordinate,
        crs: GeodeticCrs = GeodeticCrs.JGD2011,
        max_distance_meters: float = DEFAULT_MAX_DISTANCE_METERS,
    ) -> set[str]:
        """
        List the municipalities whose lots ``find_nearest`` may return.

        These are the municipalities whose town points lie within
        ``max_distance_meters`` plus ``Geocoder.NEARBY_LOT_MARGIN_METERS``;
        ``find_nearest`` adds their lots first when it has a ``cache``.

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
            Local government codes of the municipalities.

        Raises
        ------
        ValueError
            If ``max_distance_meters`` is not positive.
        RuntimeError
            If ``crs`` cannot be transformed.
        """
        return self._geocoder.list_nearby_municipalities(coordinate, crs, max_distance_meters)

    def has_parcel_shape(self, code: AddressCode | str) -> bool:
        """
        Tell whether the shape of a code is looked up in the registry maps.

        Returns
        -------
        bool
            ``True`` for land parcel numbers.

        Raises
        ------
        ValueError
            If a string code is malformed.
        """
        return self._geocoder.has_parcel_shape(self._parse_code(code))

    def find_area(
        self,
        address: str,
        *,
        is_lot_verified: bool = False,
        within: AddressCode | str | None = None,
        is_partial_match_allowed: bool = False,
    ) -> AddressArea:
        """
        Find the shape of a free-form address.

        ``find_area_code`` of the code of ``match``; the parameters and errors are those
        of the two. Without verification, unregistered lot numbers fall back to the shape
        of their town.

        Returns
        -------
        AddressArea
            Shape of the address, or of its nearest enclosing area that has one.
        """
        return self.find_area_code(
            self.encode(
                address,
                is_lot_verified=is_lot_verified,
                within=within,
                is_partial_match_allowed=is_partial_match_allowed,
            )
        )

    def find_area_code(self, code: AddressCode | str) -> AddressArea:
        """
        Find the shape of an address code.

        Towns take their shapes from the census boundaries and land parcels from the
        registry maps; blocks and residences of the residence indication have none and
        fall back to their town. With a ``cache``, the town boundaries of the
        municipality, and its registry maps for parcel numbers, are added first.

        Returns
        -------
        AddressArea
            Shape of the code, or of its nearest enclosing area that has one.

        Raises
        ------
        ValueError
            If a string code is malformed.
        AreaNotFoundError
            If neither the code nor any enclosing area below the prefecture has a shape.
        DatasetNotImportedError
            If no shape has been imported.
        RegistryDownloadError
            If the shapes of the municipality have to be added to ``cache`` and a file
            cannot be downloaded.

        Warns
        -----
        TrialDatasetWarning
            When the shape is of a land parcel.
        """
        return self._geocoder.find_area(self._parse_code(code))

    def find_areas_at(
        self,
        coordinate: GeoCoordinate,
        crs: GeodeticCrs = GeodeticCrs.JGD2011,
        *,
        is_parcel_included: bool = False,
    ) -> list[AddressArea]:
        """
        Find the towns, and optionally the land parcels, whose shapes contain a coordinate.

        With a ``cache``, the town boundaries of the municipalities whose town points lie
        within the first of ``Geocoder.NEARBY_AREA_RADII_METERS`` are added first, then
        within the next radius while no town contains the coordinate. Land parcel maps
        are added only for the municipalities of the containing towns.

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

        Raises
        ------
        DatasetNotImportedError
            If no shape has been imported.
        RegistryDownloadError
            If shapes have to be added to ``cache`` and a file cannot be downloaded.
        RuntimeError
            If ``crs`` cannot be transformed.

        Warns
        -----
        TrialDatasetWarning
            When a land parcel is listed.
        """
        return self._geocoder.find_areas_at(coordinate, crs, is_parcel_included=is_parcel_included)
