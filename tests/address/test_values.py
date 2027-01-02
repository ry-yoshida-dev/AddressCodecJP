import dataclasses

import pytest

from address_codec_jp import (
    Address,
    AddressCode,
    AddressCodec,
    LotNumber,
    LotSystem,
    Municipality,
    Prefecture,
    Town,
)
from address_codec_jp.address.designated_city import DesignatedCity


@pytest.fixture
def town(codec: AddressCodec) -> Town:
    """Provide a registered town of the sample master."""
    town = codec.resolve("131016-0011001").town
    assert town is not None
    return town


@pytest.mark.parametrize(
    ("city", "first_excluded"),
    [
        # Yokohama, Kawasaki, and Sagamihara share a prefecture; the wards of one end at the next.
        ("141003", "141305"),
        ("141305", "141500"),
        ("141500", "142"),
        ("011002", "012"),
        ("431001", "432"),
    ],
)
def test_ward_codes_end_at_the_next_city(city: str, first_excluded: str) -> None:
    assert DesignatedCity.ward_code_bounds(city) == (city, first_excluded)


def test_ward_codes_belong_to_designated_cities_only() -> None:
    with pytest.raises(ValueError, match="not a designated city"):
        _ = DesignatedCity.ward_code_bounds("131016")


@pytest.mark.parametrize("digits", ["1310", "131016", "1310a", ""])
def test_check_digit_needs_five_digits(digits: str) -> None:
    with pytest.raises(ValueError, match="five digits"):
        _ = AddressCode.with_check_digit(digits)


@pytest.mark.parametrize(
    ("numbers", "message"),
    [
        ((1, None, 3), "branch number requires"),
        ((0, None, None), "must be positive"),
        ((1, -1, None), "must be positive"),
        ((1, 2, LotNumber.MAX_NUMBER + 1), "must not exceed"),
    ],
)
def test_malformed_lot_numbers_are_rejected(
    numbers: tuple[int | None, int | None, int | None], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _ = LotNumber(*numbers, system=LotSystem.LAND_PARCEL)


def test_numbering_system_comes_with_numbers_only() -> None:
    assert LotNumber.from_numbers([], LotSystem.LAND_PARCEL) == LotNumber()
    largest = LotNumber.from_numbers([LotNumber.MAX_NUMBER], LotSystem.LAND_PARCEL)
    assert largest.numbers == [LotNumber.MAX_NUMBER]
    with pytest.raises(ValueError, match="numbering system"):
        _ = LotNumber(1)
    with pytest.raises(ValueError, match="numbering system"):
        _ = LotNumber(system=LotSystem.LAND_PARCEL)
    with pytest.raises(ValueError, match="At most three"):
        _ = LotNumber.from_numbers([1, 2, 3, 4], LotSystem.LAND_PARCEL)


def test_lot_numbers_change_their_system_and_length() -> None:
    lot = LotNumber(1, 2, 3, LotSystem.LAND_PARCEL)
    residence = lot.with_system(LotSystem.RESIDENCE_INDICATION)
    assert (residence.numbers, residence.is_land_parcel) == ([1, 2, 3], False)
    assert lot.truncated(2) == LotNumber(1, 2, system=LotSystem.LAND_PARCEL)
    assert lot.truncated(0) == lot.truncated(-1) == LotNumber()
    assert LotNumber().with_system(LotSystem.LAND_PARCEL) == LotNumber()
    assert LotNumber().truncated(1) == LotNumber()


def test_town_validation(town: Town) -> None:
    with pytest.raises(ValueError, match="at least one numbering system"):
        _ = dataclasses.replace(town, lot_systems=frozenset())
    with pytest.raises(ValueError, match="seven digits"):
        _ = dataclasses.replace(town, postal_codes=("1000005", "100-0005"))


def test_municipality_rejects_a_prefecture_code(town: Town) -> None:
    with pytest.raises(ValueError, match="is a prefecture code"):
        _ = dataclasses.replace(town.municipality, lg_code="130001")


def test_address_levels_must_enclose_each_other(town: Town) -> None:
    municipality: Municipality = town.municipality
    tokyo: Prefecture = municipality.prefecture
    saitama = Prefecture(code="11", name="埼玉県", kana="サイタマケン")
    minato = dataclasses.replace(municipality, lg_code="131032", city_name="港区")
    lot = LotNumber(1, system=LotSystem.RESIDENCE_INDICATION)
    with pytest.raises(ValueError, match="is not in prefecture 11"):
        _ = Address(saitama, municipality)
    with pytest.raises(ValueError, match="requires a municipality"):
        _ = Address(tokyo, None, town)
    with pytest.raises(ValueError, match="is not in municipality 131032"):
        _ = Address(tokyo, minato, town)
    with pytest.raises(ValueError, match="require a town"):
        _ = Address(tokyo, municipality, lot=lot)


def test_address_code_follows_its_most_detailed_level(town: Town) -> None:
    municipality = town.municipality
    lot = LotNumber(1, system=LotSystem.RESIDENCE_INDICATION)
    assert str(Address(municipality.prefecture).code) == "130001"
    assert str(Address(municipality.prefecture, municipality).code) == "131016"
    assert str(Address.for_town(town).code) == "131016-0011001"
    assert str(Address.for_town(town, lot).code) == "131016-0011001-1"
