from typing import Protocol

from address_codec_jp.address import LotNumber
from address_codec_jp.geometry import (
    AddressPoint,
    CoordinateBounds,
    RepresentativePoint,
    TownPosition,
)


class PositionSource(Protocol):
    """Read access to the representative points that locating needs."""

    @property
    def is_position_imported(self) -> bool:
        """
        Tell whether any point of a prefecture, municipality, or town is available.

        Returns
        -------
        bool
            ``True`` when points can be looked up.
        """
        ...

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
            Point of the area, or ``None`` when none is available.
        """
        ...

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
            Position of the town, or ``None`` when none is available.
        """
        ...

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
        """
        ...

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
            Point of the lot, or ``None`` when none is available.
        """
        ...

    def list_lot_points(self, bounds: CoordinateBounds) -> list[AddressPoint]:
        """
        List the points of blocks, residences, and parcels within bounds.

        Parameters
        ----------
        bounds : CoordinateBounds
            Search area on the published datums.

        Returns
        -------
        list[AddressPoint]
            Codes with lot numbers and their points.
        """
        ...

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
        ...
