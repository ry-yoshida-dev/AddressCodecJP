from enum import Enum, auto


class BoundaryCheck(Enum):
    """
    Outcome of checking a representative point against the census town boundaries.

    Attributes
    ----------
    UNCHECKED
        The boundaries of the municipality are not imported, or the point is of a
        prefecture or a designated city, which have no boundary of their own.
    ENCLOSED
        A town, oaza, or the municipality enclosing the address contains the point.
    OUTSIDE
        The boundaries are imported, but the point lies outside the municipality.
    """

    UNCHECKED = auto()
    ENCLOSED = auto()
    OUTSIDE = auto()
