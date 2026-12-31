import sqlite3
from collections.abc import Iterable, Sequence
from itertools import batched
from typing import ClassVar

from geo_coordinate import GeodeticCrs

from address_codec_jp.address import AddressCode, DesignatedCity, LotNumber
from address_codec_jp.database.storage.lot_system_column import LotSystemColumn
from address_codec_jp.database.storage.point_grid import PointGrid
from address_codec_jp.database.storage.position_changes import PositionChanges
from address_codec_jp.datasets.address_base_registry import (
    AreaPosition,
    LotEntry,
    LotPosition,
    LotRemoval,
    PositionRecord,
)
from address_codec_jp.geometry import (
    AddressPoint,
    CoordinateBounds,
    RepresentativePoint,
    TownPosition,
)


class PositionRepository:
    """
    SQLite-backed store of representative points.

    Lot numbers and their points are stored in separate tables keyed by registry
    identifiers, so a number master and its position extension can be imported in
    either order and prefecture by prefecture. Points keep the datum they are published
    on, and town and lot points are indexed by their ``PointGrid`` cell for bounding-box
    queries.

    Parameters
    ----------
    connection : sqlite3.Connection
        Open SQLite connection owned by ``AddressDatabase``.
    """

    _SCHEMA: ClassVar[tuple[str, ...]] = (
        """
        CREATE TABLE area_positions (
            lg_code TEXT PRIMARY KEY,
            longitude REAL NOT NULL,
            latitude REAL NOT NULL,
            epsg INTEGER NOT NULL
        )
        """,
        """
        CREATE TABLE town_positions (
            lg_code TEXT NOT NULL,
            machiaza_id TEXT NOT NULL,
            lot_system INTEGER NOT NULL,
            longitude REAL NOT NULL,
            latitude REAL NOT NULL,
            epsg INTEGER NOT NULL,
            cell INTEGER NOT NULL,
            PRIMARY KEY (lg_code, machiaza_id)
        ) WITHOUT ROWID
        """,
        """
        CREATE TABLE lot_entries (
            lg_code TEXT NOT NULL,
            machiaza_id TEXT NOT NULL,
            lot_system INTEGER NOT NULL,
            lot_id TEXT NOT NULL,
            block INTEGER NOT NULL,
            residence INTEGER NOT NULL,
            branch INTEGER NOT NULL,
            PRIMARY KEY (lg_code, machiaza_id, lot_system, lot_id)
        ) WITHOUT ROWID
        """,
        """
        CREATE INDEX lot_entries_by_number
        ON lot_entries (lg_code, machiaza_id, lot_system, block, residence, branch)
        """,
        """
        CREATE INDEX town_positions_by_cell ON town_positions (cell)
        """,
        """
        CREATE TABLE lot_positions (
            lg_code TEXT NOT NULL,
            machiaza_id TEXT NOT NULL,
            lot_system INTEGER NOT NULL,
            lot_id TEXT NOT NULL,
            longitude REAL NOT NULL,
            latitude REAL NOT NULL,
            epsg INTEGER NOT NULL,
            cell INTEGER NOT NULL,
            PRIMARY KEY (lg_code, machiaza_id, lot_system, lot_id)
        ) WITHOUT ROWID
        """,
        """
        CREATE INDEX lot_positions_by_cell ON lot_positions (cell)
        """,
    )
    _TOWN_KEYED_TABLES: ClassVar[tuple[str, ...]] = (
        "town_positions",
        "lot_entries",
        "lot_positions",
    )
    _ABSENT_NUMBER: ClassVar[int] = 0
    _BATCH_SIZE: ClassVar[int] = 10000

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection: sqlite3.Connection = connection
        self._grid: PointGrid = PointGrid()

    def create_schema(self) -> None:
        """Create the position tables."""
        for statement in self._SCHEMA:
            _ = self._connection.execute(statement)

    @property
    def is_position_imported(self) -> bool:
        """
        Tell whether any representative point has been imported.

        Returns
        -------
        bool
            ``True`` when a point of a prefecture, municipality, or town is stored.
        """
        row = self._fetch_first(
            "SELECT EXISTS (SELECT 1 FROM area_positions) "
            + "OR EXISTS (SELECT 1 FROM town_positions)",
            (),
        )
        return row is not None and bool(row[0])

    @property
    def is_lot_imported(self) -> bool:
        """
        Tell whether any block, residence, or parcel number has been imported.

        Returns
        -------
        bool
            ``True`` when a block, residence, or parcel master has been imported.
        """
        row = self._fetch_first("SELECT EXISTS (SELECT 1 FROM lot_entries)", ())
        return row is not None and bool(row[0])

    def has_lots(self, lg_code: str, machiaza_id: str) -> bool:
        """
        Tell whether any lot number of a town has been imported.

        Parameters
        ----------
        lg_code : str
            Six-digit local government code.
        machiaza_id : str
            Seven-digit town identifier.

        Returns
        -------
        bool
            ``True`` when a block, residence, or parcel of the town is stored.
        """
        row = self._fetch_first(
            "SELECT EXISTS (SELECT 1 FROM lot_entries WHERE lg_code = ? AND machiaza_id = ?)",
            (lg_code, machiaza_id),
        )
        return row is not None and bool(row[0])

    def contains_lot(self, lg_code: str, machiaza_id: str, lot: LotNumber) -> bool:
        """
        Tell whether lot numbers are registered in a town under their numbering system.

        Parameters
        ----------
        lg_code : str
            Six-digit local government code.
        machiaza_id : str
            Seven-digit town identifier.
        lot : LotNumber
            Lot numbers with a block. A residence indication block or residence without
            its further numbers counts when any residence or branch within it is
            registered. Land parcel numbers must match exactly, because a branch is a
            separate parcel.

        Returns
        -------
        bool
            ``True`` when a block, residence, or parcel with the numbers is stored.

        Raises
        ------
        ValueError
            If ``lot`` has no block number.
        """
        lot_system, *number_columns = self._to_number_columns(lot)
        conditions = ["lg_code = ?", "machiaza_id = ?", "lot_system = ?", "block = ?"]
        parameters: list[str | int] = [lg_code, machiaza_id, lot_system, number_columns[0]]
        for column, number, value in zip(
            ("residence", "branch"),
            (lot.residence, lot.branch),
            number_columns[1:],
            strict=True,
        ):
            if number is not None or lot.is_land_parcel:
                conditions.append(f"{column} = ?")
                parameters.append(value)
        row = self._fetch_first(
            "SELECT EXISTS (SELECT 1 FROM lot_entries WHERE " + " AND ".join(conditions) + ")",
            parameters,
        )
        return row is not None and bool(row[0])

    def save_all(self, records: Iterable[PositionRecord]) -> PositionChanges:
        """
        Store records, replacing records with the same identifiers.

        Runs within the caller's transaction. Removals delete the lot numbers of abolished
        lots, so that a newer number master drops them; their points stay unused, because
        lots are located through numbers.

        Parameters
        ----------
        records : Iterable[PositionRecord]
            Records read from the registry.

        Returns
        -------
        PositionChanges
            Numbers of stored records and of removed lot numbers.
        """
        stored_count = 0
        removed_count = 0
        for chunk in batched(records, self._BATCH_SIZE):
            removals = [record for record in chunk if isinstance(record, LotRemoval)]
            self._save_chunk(chunk)
            stored_count += len(chunk) - len(removals)
            removed_count += self._connection.executemany(
                "DELETE FROM lot_entries WHERE lg_code = ? AND machiaza_id = ? "
                + "AND lot_system = ? AND lot_id = ?",
                [
                    (
                        removal.lg_code,
                        removal.machiaza_id,
                        LotSystemColumn.encode(removal.lot_system),
                        removal.lot_id,
                    )
                    for removal in removals
                ],
            ).rowcount
        return PositionChanges(stored_count=stored_count, removed_count=removed_count)

    def _save_chunk(self, records: Sequence[PositionRecord]) -> None:
        area_rows: list[tuple[str, float, float, int]] = []
        town_rows: list[tuple[str, str, int, float, float, int, int]] = []
        entry_rows: list[tuple[str | int, ...]] = []
        lot_position_rows: list[tuple[str, str, int, str, float, float, int, int]] = []
        for record in records:
            match record:
                case AreaPosition(lg_code=lg_code, point=point):
                    area_rows.append((lg_code, point.longitude, point.latitude, point.crs.epsg))
                case TownPosition():
                    town_rows.append(
                        (
                            record.lg_code,
                            record.machiaza_id,
                            LotSystemColumn.encode(record.lot_system),
                            record.point.longitude,
                            record.point.latitude,
                            record.point.crs.epsg,
                            self._grid.cell_of(record.point.latitude, record.point.longitude),
                        )
                    )
                case LotEntry():
                    _, *number_columns = self._to_number_columns(record.lot)
                    entry_rows.append(
                        (
                            record.lg_code,
                            record.machiaza_id,
                            LotSystemColumn.encode(record.lot_system),
                            record.lot_id,
                            *number_columns,
                        )
                    )
                case LotPosition():
                    lot_position_rows.append(
                        (
                            record.lg_code,
                            record.machiaza_id,
                            LotSystemColumn.encode(record.lot_system),
                            record.lot_id,
                            record.point.longitude,
                            record.point.latitude,
                            record.point.crs.epsg,
                            self._grid.cell_of(record.point.latitude, record.point.longitude),
                        )
                    )
                case LotRemoval():
                    pass
        _ = self._connection.executemany(
            "INSERT OR REPLACE INTO area_positions VALUES (?, ?, ?, ?)", area_rows
        )
        _ = self._connection.executemany(
            "INSERT OR REPLACE INTO town_positions VALUES (?, ?, ?, ?, ?, ?, ?)", town_rows
        )
        _ = self._connection.executemany(
            "INSERT OR REPLACE INTO lot_entries VALUES (?, ?, ?, ?, ?, ?, ?)", entry_rows
        )
        _ = self._connection.executemany(
            "INSERT OR REPLACE INTO lot_positions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            lot_position_rows,
        )

    def remove_orphans(self) -> int:
        """
        Remove points and lot numbers of areas that are not in the town table.

        Runs within the caller's transaction.

        Prefecture and designated city points are kept, because neither has a row of its
        own: the towns of a designated city are registered under its wards.

        Returns
        -------
        int
            Number of removed rows.
        """
        removed_count = 0
        designated_city_placeholders = ", ".join("?" * len(DesignatedCity.CODES))
        removed_count += self._connection.execute(
            "DELETE FROM area_positions WHERE substr(lg_code, 3, 3) != '000' "
            + "AND lg_code NOT IN (SELECT lg_code FROM towns) "
            + f"AND lg_code NOT IN ({designated_city_placeholders})",
            DesignatedCity.CODES,
        ).rowcount
        for table in self._TOWN_KEYED_TABLES:
            removed_count += self._connection.execute(
                f"DELETE FROM {table} WHERE NOT EXISTS (SELECT 1 FROM towns AS t "
                + f"WHERE t.lg_code = {table}.lg_code AND t.machiaza_id = {table}.machiaza_id)"
            ).rowcount
        return removed_count

    def find_area(self, lg_code: str) -> RepresentativePoint | None:
        """
        Fetch the point of a prefecture or municipality.

        Parameters
        ----------
        lg_code : str
            Six-digit local government code.

        Returns
        -------
        RepresentativePoint | None
            Point of the area, or ``None`` when none is imported.
        """
        row = self._fetch_first(
            "SELECT longitude, latitude, epsg FROM area_positions WHERE lg_code = ?",
            (lg_code,),
        )
        return None if row is None else self._to_point(row)

    def find_town(self, lg_code: str, machiaza_id: str) -> TownPosition | None:
        """
        Fetch the point and lot numbering of a town.

        Parameters
        ----------
        lg_code : str
            Six-digit local government code.
        machiaza_id : str
            Seven-digit town identifier.

        Returns
        -------
        TownPosition | None
            Position of the town, or ``None`` when none is imported.
        """
        row = self._fetch_first(
            "SELECT lot_system, longitude, latitude, epsg FROM town_positions "
            + "WHERE lg_code = ? AND machiaza_id = ?",
            (lg_code, machiaza_id),
        )
        if row is None:
            return None
        return TownPosition(
            lg_code=lg_code,
            machiaza_id=machiaza_id,
            lot_system=LotSystemColumn.decode(row[0]),
            point=self._to_point(row[1:]),
        )

    def list_points_within_oaza(self, lg_code: str, machiaza_id: str) -> list[RepresentativePoint]:
        """
        List the points of the chome and koaza of an oaza.

        Parameters
        ----------
        lg_code : str
            Six-digit local government code.
        machiaza_id : str
            Seven-digit town identifier of the oaza.

        Returns
        -------
        list[RepresentativePoint]
            Points ordered by town identifier, without that of the oaza itself.

        Raises
        ------
        ValueError
            If ``machiaza_id`` is not that of an oaza.
        """
        if not AddressCode(lg_code=lg_code, machiaza_id=machiaza_id).is_oaza:
            raise ValueError(f"machiaza_id must be that of an oaza, got {machiaza_id!r}.")
        # The identifiers of an oaza's chome and koaza differ from its own only in the
        # last three digits, so they are the range right after it in the primary key.
        rows: list[tuple[object, ...]] = self._connection.execute(
            "SELECT longitude, latitude, epsg FROM town_positions "
            + "WHERE lg_code = ? AND machiaza_id > ? AND machiaza_id <= ? ORDER BY machiaza_id",
            (lg_code, machiaza_id, f"{machiaza_id[:4]}999"),
        ).fetchall()
        return [self._to_point(row) for row in rows]

    def find_lot(
        self, lg_code: str, machiaza_id: str, lot: LotNumber
    ) -> RepresentativePoint | None:
        """
        Fetch the point of a block, residence, or parcel by its numbers.

        Parameters
        ----------
        lg_code : str
            Six-digit local government code.
        machiaza_id : str
            Seven-digit town identifier.
        lot : LotNumber
            Lot numbers with a block, looked up in their numbering system.

        Returns
        -------
        RepresentativePoint | None
            Point of the lot, or ``None`` when no point is imported.

        Raises
        ------
        ValueError
            If ``lot`` has no block number.
        """
        row = self._fetch_first(
            "SELECT p.longitude, p.latitude, p.epsg FROM lot_entries AS e "
            + "JOIN lot_positions AS p USING (lg_code, machiaza_id, lot_system, lot_id) "
            + "WHERE e.lg_code = ? AND e.machiaza_id = ? AND e.lot_system = ? "
            + "AND e.block = ? AND e.residence = ? AND e.branch = ? "
            + "ORDER BY e.lot_id LIMIT 1",
            (lg_code, machiaza_id, *self._to_number_columns(lot)),
        )
        return None if row is None else self._to_point(row)

    def list_lot_points(self, bounds: CoordinateBounds) -> list[AddressPoint]:
        """
        List the points of blocks, residences, and parcels within bounds.

        Only lots whose number master and position extension are both imported are listed.

        Parameters
        ----------
        bounds : CoordinateBounds
            Search area on the published datums.

        Returns
        -------
        list[AddressPoint]
            Codes with lot numbers and their points.
        """
        rows = self._fetch_within(
            "SELECT p.lg_code, p.machiaza_id, e.lot_system, e.block, e.residence, e.branch, "
            + "p.longitude, p.latitude, p.epsg FROM lot_positions AS p "
            + "JOIN lot_entries AS e USING (lg_code, machiaza_id, lot_system, lot_id) "
            + "WHERE p.cell BETWEEN ? AND ? "
            + "AND p.latitude BETWEEN ? AND ? AND p.longitude BETWEEN ? AND ?",
            bounds,
        )
        return [
            AddressPoint(
                code=AddressCode(
                    lg_code=str(row[0]),
                    machiaza_id=str(row[1]),
                    lot=self._to_lot(row[2], row[3:6]),
                ),
                point=self._to_point(row[6:]),
            )
            for row in rows
        ]

    def list_town_points(self, bounds: CoordinateBounds) -> list[AddressPoint]:
        """
        List the points of towns within bounds.

        Parameters
        ----------
        bounds : CoordinateBounds
            Search area on the published datums.

        Returns
        -------
        list[AddressPoint]
            Town codes and their points.
        """
        rows = self._fetch_within(
            "SELECT lg_code, machiaza_id, longitude, latitude, epsg FROM town_positions "
            + "WHERE cell BETWEEN ? AND ? "
            + "AND latitude BETWEEN ? AND ? AND longitude BETWEEN ? AND ?",
            bounds,
        )
        return [
            AddressPoint(
                code=AddressCode(lg_code=str(row[0]), machiaza_id=str(row[1])),
                point=self._to_point(row[2:]),
            )
            for row in rows
        ]

    def _fetch_within(self, statement: str, bounds: CoordinateBounds) -> list[tuple[object, ...]]:
        bound_parameters = (
            bounds.south_degrees,
            bounds.north_degrees,
            bounds.west_degrees,
            bounds.east_degrees,
        )
        rows: list[tuple[object, ...]] = []
        for first_cell, last_cell in self._grid.row_ranges(bounds):
            rows.extend(
                self._connection.execute(
                    statement, (first_cell, last_cell, *bound_parameters)
                ).fetchall()
            )
        return rows

    def _to_lot(self, lot_system: object, numbers: tuple[object, ...]) -> LotNumber:
        if not all(isinstance(number, int) for number in numbers):
            raise RuntimeError(f"Malformed lot numbers: {numbers!r}.")
        return LotNumber.from_numbers(
            [number for number in numbers if isinstance(number, int) and number],
            LotSystemColumn.decode(lot_system),
        )

    def _fetch_first(
        self, statement: str, parameters: Sequence[str | int]
    ) -> tuple[object, ...] | None:
        rows: list[tuple[object, ...]] = self._connection.execute(statement, parameters).fetchmany(
            1
        )
        return rows[0] if rows else None

    def _to_number_columns(self, lot: LotNumber) -> tuple[int, int, int, int]:
        if lot.block is None or lot.system is None:
            raise ValueError("A lot position requires a block number.")
        return (
            LotSystemColumn.encode(lot.system),
            lot.block,
            self._ABSENT_NUMBER if lot.residence is None else lot.residence,
            self._ABSENT_NUMBER if lot.branch is None else lot.branch,
        )

    def _to_point(self, row: tuple[object, ...]) -> RepresentativePoint:
        longitude, latitude, epsg = row
        if not (
            isinstance(longitude, float) and isinstance(latitude, float) and isinstance(epsg, int)
        ):
            raise RuntimeError(f"Malformed position row: {row!r}.")
        return RepresentativePoint(longitude=longitude, latitude=latitude, crs=GeodeticCrs(epsg))
