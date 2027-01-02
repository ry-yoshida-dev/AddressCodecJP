import warnings
import zipfile
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

import pytest
from geo_coordinate import GeoCoordinate, GeodeticCrs

from address_codec_jp import (
    AddressCode,
    AddressCodec,
    AddressLevel,
    AddressLocation,
    AddressNotFoundError,
    AreaShape,
    BoundaryCheck,
    BoundaryUnavailableWarning,
    DatasetNotImportedError,
    PositionNotFoundError,
    RegistryDownloadError,
    RegistryFormatError,
    RegistryImporter,
    TrialDatasetWarning,
)
from address_codec_jp.database.storage import CensusAreaRecord
from address_codec_jp.datasets.address_base_registry import (
    AbrCsvFile,
    AbrDataset,
    AbrPositionCsvReader,
    LotEntry,
    LotRemoval,
)
from address_codec_jp.geocoding import EnclosingAreaFinder, Geocoder
from address_codec_jp.geometry import Polygon
from tests.fixture_paths import FIXTURE_DIRECTORY

POSITION_FIXTURES: list[Path] = sorted((FIXTURE_DIRECTORY / "positions").glob("*.csv"))


def degrees(location: AddressLocation) -> tuple[float, float]:
    """Latitude and longitude of a location in degrees."""
    return (location.latitude_degrees, location.longitude_degrees)


@pytest.mark.parametrize(
    ("address", "located_code", "level", "expected_degrees"),
    [
        (
            "千代田区丸の内1-2-3",
            "131016-0011001-2-3",
            AddressLevel.RESIDENCE,
            (35.682456, 139.765123),
        ),
        ("千代田区丸の内1-2-9", "131016-0011001-2", AddressLevel.BLOCK, (35.682, 139.765)),
        ("千代田区丸の内1-2", "131016-0011001-2", AddressLevel.BLOCK, (35.682, 139.765)),
        ("千代田区丸の内1-7", "131016-0011001", AddressLevel.TOWN, (35.68156, 139.767201)),
        ("千代田区丸の内1-5", "131016-0011001", AddressLevel.TOWN, (35.68156, 139.767201)),
        ("千代田区丸の内1-2-4", "131016-0011001-2", AddressLevel.BLOCK, (35.682, 139.765)),
        ("千代田区丸の内3丁目", "131016-0011000", AddressLevel.TOWN, (35.68028, 139.7656005)),
        ("三芳町竹間沢123-4", "113247-0001000-p123-4", AddressLevel.RESIDENCE, (35.8362, 139.5321)),
        ("三芳町竹間沢123-5", "113247-0001000", AddressLevel.TOWN, (35.835, 139.531)),
        ("三芳町竹間沢124-1", "113247-0001000", AddressLevel.TOWN, (35.835, 139.531)),
        ("三芳町竹間沢字東12", "113247-0001000", AddressLevel.TOWN, (35.835, 139.531)),
        ("台東区浅草橋", "131067-0004000", AddressLevel.TOWN, (35.697, 139.785)),
        ("台東区浅草橋1丁目", "131067-0004001", AddressLevel.TOWN, (35.697, 139.785)),
        ("東京都", "130001", AddressLevel.PREFECTURE, (35.689568, 139.691717)),
        ("港区六本木6丁目", "130001", AddressLevel.PREFECTURE, (35.689568, 139.691717)),
    ],
)
def test_locate_falls_back_to_the_nearest_area_with_a_point(
    located_codec: AddressCodec,
    address: str,
    located_code: str,
    level: AddressLevel,
    expected_degrees: tuple[float, float],
) -> None:
    location = located_codec.locate(address)
    assert str(location.located_code) == located_code
    assert location.level is level
    assert location.crs is GeodeticCrs.JGD2011
    assert degrees(location) == pytest.approx(expected_degrees, abs=1e-6)


def test_oaza_without_a_point_is_located_at_the_mean_of_its_chome(
    importer: RegistryImporter, located_codec: AddressCodec, tmp_path: Path
) -> None:
    path = tmp_path / "second_chome.csv"
    _ = path.write_text(
        "lg_code,machiaza_id,rsdt_addr_flg,rep_lon,rep_lat,rep_srid,rep_scale\n"
        + "131067,0004002,1,139.787,35.699,EPSG:6668,25000\n",
        encoding="utf-8",
    )
    _ = importer.import_file(path)
    oaza = located_codec.locate("台東区浅草橋")
    assert oaza.is_exact
    assert degrees(oaza) == pytest.approx((35.698, 139.786), abs=1e-6)


def test_residence_indication_town_ignores_parcels(located_codec: AddressCodec) -> None:
    location = located_codec.locate("千代田区丸の内1-2-3")
    assert location.is_exact
    assert degrees(location) != pytest.approx((35.6, 139.7), abs=1e-3)


def test_locate_code_accepts_string_and_code(located_codec: AddressCodec) -> None:
    by_text = located_codec.locate_code("131016-0011001-2-3")
    by_code = located_codec.locate_code(by_text.code)
    assert by_text.located_code == by_code.located_code
    assert by_text.coordinate == by_code.coordinate


def test_locate_within_an_area(located_codec: AddressCodec) -> None:
    assert str(located_codec.locate("丸の内1-2-3", within="130001").code) == "131016-0011001-2-3"
    with pytest.raises(AddressNotFoundError):
        _ = located_codec.locate("丸の内1-2-3", within="340006")


def test_locate_verifies_lot_numbers(located_codec: AddressCodec) -> None:
    with pytest.raises(AddressNotFoundError, match="not registered"):
        _ = located_codec.locate("千代田区丸の内1-999-999", is_lot_verified=True)


def test_locate_on_another_datum(located_codec: AddressCodec) -> None:
    on_jgd2011 = located_codec.locate("千代田区丸の内1-2-3")
    on_tokyo = located_codec.locate("千代田区丸の内1-2-3", GeodeticCrs.TOKYO)
    assert on_tokyo.crs is GeodeticCrs.TOKYO
    shift = float(on_jgd2011.coordinate.distance_to(on_tokyo.coordinate).meter.flat[0])
    assert 300.0 < shift < 600.0


def test_import_order_does_not_matter(importer: RegistryImporter, codec: AddressCodec) -> None:
    for path in reversed(POSITION_FIXTURES):
        _ = importer.import_file(path)
    assert codec.locate("千代田区丸の内1-2-3").level is AddressLevel.RESIDENCE


def test_reimport_replaces_rows(
    importer: RegistryImporter, located_codec: AddressCodec, tmp_path: Path
) -> None:
    moved = tmp_path / "moved.csv"
    _ = moved.write_text(
        "lg_code,rep_lon,rep_lat,rep_srid\n130001,139.0,35.0,EPSG:6668\n", encoding="utf-8"
    )
    summary = importer.import_file(moved)
    assert (summary.dataset, summary.stored_count) == (AbrDataset.PREFECTURE_POSITION, 1)
    assert degrees(located_codec.locate("東京都")) == pytest.approx((35.0, 139.0))


def test_import_reads_zip_archives(
    importer: RegistryImporter, codec: AddressCodec, tmp_path: Path
) -> None:
    archive_path = tmp_path / "mt_pref_pos_all.csv.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.write(FIXTURE_DIRECTORY / "positions" / "mt_pref_pos_sample.csv", "pref.csv")
    assert importer.import_file(archive_path).stored_count == 2
    assert codec.locate("東京都").level is AddressLevel.PREFECTURE


def test_locate_without_positions_fails_clearly(codec: AddressCodec) -> None:
    with pytest.raises(DatasetNotImportedError, match="No positions"):
        _ = codec.locate("東京都")


def test_locate_without_any_enclosing_point_raises(located_codec: AddressCodec) -> None:
    with pytest.raises(PositionNotFoundError, match="No position is imported"):
        _ = located_codec.locate("広島県府中市府川町5")


def test_position_reader_rejects_the_town_master() -> None:
    with pytest.raises(RegistryFormatError, match="AbrTownCsvReader"):
        _ = list(AbrPositionCsvReader().read(FIXTURE_DIRECTORY / "mt_town_sample.csv"))


def test_failed_import_stores_nothing(
    importer: RegistryImporter, located_codec: AddressCodec, tmp_path: Path
) -> None:
    broken = tmp_path / "broken.csv"
    _ = broken.write_text(
        "lg_code,rep_lon,rep_lat,rep_srid\n130001,139.0,35.0,EPSG:6668\n130001,139.0,35.0,EPSG:1\n",
        encoding="utf-8",
    )
    with pytest.raises(RegistryFormatError, match="Row 3"):
        _ = importer.import_file(broken)
    assert degrees(located_codec.locate("東京都")) == pytest.approx((35.689568, 139.691717))


@pytest.mark.parametrize(
    ("file_name", "dataset"),
    [
        ("mt_pref_pos_sample.csv", AbrDataset.PREFECTURE_POSITION),
        ("mt_city_pos_sample.csv", AbrDataset.MUNICIPALITY_POSITION),
        ("mt_town_pos_sample.csv", AbrDataset.TOWN_POSITION),
        ("mt_rsdtdsp_blk_sample.csv", AbrDataset.BLOCK),
        ("mt_rsdtdsp_blk_pos_sample.csv", AbrDataset.BLOCK_POSITION),
        ("mt_rsdtdsp_rsdt_sample.csv", AbrDataset.RESIDENCE),
        ("mt_rsdtdsp_rsdt_pos_sample.csv", AbrDataset.RESIDENCE_POSITION),
        ("mt_parcel_sample.csv", AbrDataset.PARCEL),
        ("mt_parcel_pos_sample.csv", AbrDataset.PARCEL_POSITION),
    ],
)
def test_dataset_is_detected_by_header(file_name: str, dataset: AbrDataset) -> None:
    assert AbrCsvFile(FIXTURE_DIRECTORY / "positions" / file_name).detect_dataset() is dataset


def test_third_lot_numbers_are_read_and_abolished_lots_removed() -> None:
    reader = AbrPositionCsvReader()
    positions = FIXTURE_DIRECTORY / "positions"
    block_records = list(reader.read(positions / "mt_rsdtdsp_blk_sample.csv"))
    assert [type(record) for record in block_records] == [LotEntry, LotRemoval]
    residences = list(reader.read(positions / "mt_rsdtdsp_rsdt_sample.csv"))
    assert [record.lot.numbers for record in residences if isinstance(record, LotEntry)] == [
        [2, 3],
        [2, 4, 1],
    ]
    assert len(list(reader.read(positions / "mt_parcel_sample.csv"))) == 6


def test_newer_master_removes_abolished_lots(
    importer: RegistryImporter, located_codec: AddressCodec, tmp_path: Path
) -> None:
    assert located_codec.locate("千代田区丸の内1-2").level is AddressLevel.BLOCK
    newer_master = tmp_path / "mt_rsdtdsp_blk_newer.csv"
    _ = newer_master.write_text(
        "lg_code,machiaza_id,blk_id,city,oaza_cho,chome,blk_num,ablt_date\n"
        + "131016,0011001,001,千代田区,丸の内,一丁目,2,2026-04-01\n",
        encoding="utf-8",
    )
    summary = importer.import_file(newer_master)
    assert (summary.stored_count, summary.removed_count) == (0, 1)
    assert located_codec.locate("千代田区丸の内1-2").level is AddressLevel.TOWN


def test_location_coordinate_is_a_geo_coordinate(located_codec: AddressCodec) -> None:
    location = located_codec.locate("東京都")
    assert isinstance(location.coordinate, GeoCoordinate)


def test_fallback_location_is_not_exact(located_codec: AddressCodec) -> None:
    location = located_codec.locate("千代田区丸の内1-2-9")
    assert str(location.code) == "131016-0011001-2-9"
    assert not location.is_exact


def box(west: float, south: float, east: float, north: float) -> AreaShape:
    """Rectangle in longitude and latitude degrees."""
    return AreaShape(
        (Polygon(((west, south), (east, south), (east, north), (west, north), (west, south))),)
    )


def save_miyoshi_areas(
    importer: RegistryImporter, areas: list[tuple[AreaShape, frozenset[AddressCode]]]
) -> None:
    """Store census areas of 三芳町 under consecutive census codes."""
    _ = importer.database.areas.save_census_areas(
        CensusAreaRecord(
            key_code=f"11324{index:04d}",
            lg_code="113247",
            name=f"area {index}",
            shape=shape,
            is_land=True,
            towns=towns,
        )
        for index, (shape, towns) in enumerate(areas)
    )


CHIKUMAZAWA: frozenset[AddressCode] = frozenset({AddressCode.parse("113247-0001000")})
AROUND_TOWN_POINT: AreaShape = box(139.5305, 35.8345, 139.5315, 35.8355)
AROUND_PARCEL_POINT: AreaShape = box(139.5318, 35.8358, 139.5325, 35.8365)


def test_location_tells_the_town_containing_its_point(
    importer: RegistryImporter, located_codec: AddressCodec
) -> None:
    save_miyoshi_areas(importer, [(box(139.53, 35.83, 139.54, 35.84), CHIKUMAZAWA)])
    location = located_codec.locate("三芳町竹間沢123-4")
    assert location.is_exact
    assert location.boundary_check is BoundaryCheck.ENCLOSED
    assert location.enclosing_code == AddressCode.parse("113247-0001000")


def test_point_outside_its_town_is_kept_with_its_municipality(
    importer: RegistryImporter, located_codec: AddressCodec
) -> None:
    save_miyoshi_areas(
        importer,
        [(AROUND_TOWN_POINT, CHIKUMAZAWA), (AROUND_PARCEL_POINT, frozenset())],
    )
    location = located_codec.locate("三芳町竹間沢123-4")
    assert location.is_exact
    assert location.boundary_check is BoundaryCheck.ENCLOSED
    assert location.enclosing_code == AddressCode.parse("113247")


def test_point_outside_its_municipality_is_told_apart_from_unchecked(
    importer: RegistryImporter, located_codec: AddressCodec
) -> None:
    save_miyoshi_areas(importer, [(AROUND_TOWN_POINT, CHIKUMAZAWA)])
    location = located_codec.locate("三芳町竹間沢123-4")
    assert location.is_exact
    assert location.boundary_check is BoundaryCheck.OUTSIDE
    assert location.enclosing_code is None


def test_point_in_a_neighboring_ward_is_not_enclosed_by_the_city(
    importer: RegistryImporter,
) -> None:
    neighbor = CensusAreaRecord(
        key_code="141020001",
        lg_code="141020",
        name="neighbor",
        shape=box(139.0, 35.0, 140.0, 36.0),
        is_land=True,
        towns=frozenset(),
    )
    own = replace(
        neighbor, key_code="141010001", lg_code="141011", shape=box(138.0, 35.0, 138.5, 36.0)
    )
    _ = importer.database.areas.save_census_areas([neighbor, own])
    finder = EnclosingAreaFinder(importer.database.areas)
    code = AddressCode.parse("141011")
    checked = finder.check(
        AddressLocation(
            code=code,
            located_code=code,
            coordinate=GeoCoordinate.from_degrees(35.5, 139.5),
            crs=GeodeticCrs.JGD2011,
        )
    )
    assert checked.boundary_check is BoundaryCheck.OUTSIDE
    assert checked.enclosing_code is None


def test_enclosing_code_is_given_only_for_an_enclosed_point() -> None:
    code = AddressCode.parse("113247")
    with pytest.raises(ValueError, match="exactly when the point is enclosed"):
        _ = AddressLocation(
            code=code,
            located_code=code,
            coordinate=GeoCoordinate.from_degrees(35.8, 139.5),
            crs=GeodeticCrs.JGD2011,
            enclosing_code=code,
        )


class FailingBoundarySupplier:
    """Supplier whose town boundaries cannot be downloaded."""

    def ensure_lots(self, lg_codes: Iterable[str]) -> None:
        """Add nothing; the lots are already imported."""
        del lg_codes

    def ensure_areas(self, lg_codes: Iterable[str], *, is_parcel_included: bool) -> None:
        """Fail as an unreachable server does."""
        del lg_codes, is_parcel_included
        raise RegistryDownloadError("unreachable")


@pytest.mark.usefixtures("located_codec")
def test_point_is_returned_unchecked_when_boundaries_cannot_be_added(
    importer: RegistryImporter,
) -> None:
    database = importer.database
    geocoder = Geocoder(
        database.towns, database.positions, database.areas, FailingBoundarySupplier()
    )
    with pytest.warns(BoundaryUnavailableWarning, match="113247.*unreachable"):
        location = geocoder.locate(AddressCode.parse("113247-0001000-p123-4"), GeodeticCrs.JGD2011)
    assert location.is_exact
    assert location.boundary_check is BoundaryCheck.UNCHECKED


def test_area_located_at_an_oaza_registered_only_by_its_koaza_is_named(
    located_codec: AddressCodec,
) -> None:
    location = located_codec.locate_code("014052-0001001")

    assert str(location.located_code) == "014052-0001000"
    assert located_codec.decode("014052-0001001") == (
        f"{located_codec.decode(location.located_code)}字山の上"
    )


@pytest.mark.usefixtures("located_codec")
def test_boundaries_are_not_added_for_a_point_asked_for_unchecked(
    importer: RegistryImporter,
) -> None:
    database = importer.database
    code = AddressCode.parse("113247-0001000")
    geocoder = Geocoder(
        database.towns, database.positions, database.areas, FailingBoundarySupplier()
    )
    with pytest.warns(BoundaryUnavailableWarning):
        checked = geocoder.locate(code, GeodeticCrs.JGD2011)
    with warnings.catch_warnings():
        warnings.simplefilter("error", BoundaryUnavailableWarning)
        unchecked = geocoder.locate(code, GeodeticCrs.JGD2011, is_boundary_checked=False)
    assert unchecked == checked


def test_point_asked_for_unchecked_is_the_same_as_the_checked_one(
    located_codec: AddressCodec, importer: RegistryImporter
) -> None:
    town = CensusAreaRecord(
        key_code="113247001",
        lg_code="113247",
        name="竹間沢",
        shape=box(139.0, 35.0, 140.0, 36.0),
        is_land=True,
        towns=frozenset(),
    )
    _ = importer.database.areas.save_census_areas([town])
    address = "三芳町竹間沢123-4"
    checked = located_codec.locate(address)
    unchecked = located_codec.locate(address, is_boundary_checked=False)
    assert checked.boundary_check is BoundaryCheck.ENCLOSED
    assert unchecked == replace(
        checked, enclosing_code=None, boundary_check=BoundaryCheck.UNCHECKED
    )
    assert located_codec.locate_code(checked.code, is_boundary_checked=False) == unchecked


def test_point_is_not_checked_without_boundaries(located_codec: AddressCodec) -> None:
    location = located_codec.locate("三芳町竹間沢123-4")
    assert location.is_exact
    assert location.boundary_check is BoundaryCheck.UNCHECKED
    assert location.enclosing_code is None


@pytest.mark.parametrize("address", ["千代田区丸の内1-2-3", "三芳町竹間沢123-4"])
def test_points_below_the_town_warn_of_trial_data(
    located_codec: AddressCodec, address: str
) -> None:
    with pytest.warns(TrialDatasetWarning, match="only as a trial") as caught:
        _ = located_codec.locate(address)
    assert [Path(warning.filename).name for warning in caught] == [Path(__file__).name]


@pytest.mark.parametrize("address", ["千代田区丸の内1-7", "台東区浅草橋1丁目", "東京都"])
def test_points_of_towns_and_wider_areas_do_not_warn(
    located_codec: AddressCodec, address: str
) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error", TrialDatasetWarning)
        _ = located_codec.locate(address)
