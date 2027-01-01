import json
import struct
import zipfile
from pathlib import Path

import pytest
from geo_coordinate import GeoCoordinate

from address_codec_jp import (
    AddressCode,
    AddressCodec,
    AddressDatabase,
    AddressLevel,
    AreaImport,
    AreaImporter,
    AreaNotFoundError,
    AreaShape,
    AreaSource,
    BoundaryDownloader,
    BoundaryFormatError,
    DatabaseCache,
    DatasetNotImportedError,
    RegistryDownloader,
    RegistryDownloadError,
    RegistryImporter,
)
from address_codec_jp.database.storage import CensusAreaRecord
from address_codec_jp.datasets.boundaries import (
    CensusBoundaryReader,
    RegistryMapReader,
    ShapefileReader,
)
from address_codec_jp.frontends.cli import CommandLineInterface
from address_codec_jp.geometry import Polygon, Ring
from tests.fixture_paths import FIXTURE_DIRECTORY

AREA_DIRECTORY: Path = FIXTURE_DIRECTORY / "areas"
CENSUS_BOUNDARY: Path = AREA_DIRECTORY / "census_boundary_131016.zip"
REGISTRY_MAP: Path = AREA_DIRECTORY / "registry_map_113247.xml"
LOCAL_REGISTRY_MAP: Path = AREA_DIRECTORY / "registry_map_local_113247.xml"
MARUNOUCHI_1: GeoCoordinate = GeoCoordinate.from_degrees(35.6822, 139.7660)
PARCEL_CENTER: GeoCoordinate = GeoCoordinate.from_degrees(35.8362, 139.5321)
SQUARE: Polygon = Polygon(((0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0), (0.0, 0.0)))


@pytest.fixture
def area_importer(importer: RegistryImporter) -> AreaImporter:
    """Provide an area importer on the database of ``importer``."""
    return AreaImporter(importer.database)


@pytest.fixture
def area_codec(importer: RegistryImporter, area_importer: AreaImporter) -> AddressCodec:
    """Provide a codec whose database holds the sample census boundaries and parcel map."""
    _ = area_importer.import_file(CENSUS_BOUNDARY, "131016")
    _ = area_importer.import_file(REGISTRY_MAP, "113247")
    return AddressCodec(importer.database)


def test_polygon_contains_positions_outside_its_holes() -> None:
    hole = ((0.5, 0.5), (1.0, 0.5), (1.0, 1.0), (0.5, 1.0), (0.5, 0.5))
    polygon = Polygon(SQUARE.exterior, (hole,))
    assert polygon.contains(1.5, 1.5)
    assert not polygon.contains(0.7, 0.7)
    assert not polygon.contains(3.0, 1.0)
    assert not Polygon.is_clockwise(SQUARE.exterior)


def write_shapefile(path: Path, rings: list[Ring]) -> Path:
    points = [position for ring in rings for position in ring]
    part_starts = [sum(len(ring) for ring in rings[:index]) for index in range(len(rings))]
    content = (
        struct.pack("<i4d2i", 5, 0.0, 0.0, 2.0, 2.0, len(rings), len(points))
        + struct.pack(f"<{len(rings)}i", *part_starts)
        + struct.pack(f"<{2 * len(points)}d", *(value for point in points for value in point))
    )
    shapes = bytes(100) + struct.pack(">2i", 1, len(content) // 2) + content
    field = b"NAME".ljust(11, b"\0") + b"C" + bytes(4) + bytes([1]) + bytes(15)
    table = struct.pack("<4xIHH20x", 1, 65, 2) + field + b"\r" + b" A"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("area.shp", shapes)
        archive.writestr("area.dbf", table)
    return path


@pytest.mark.parametrize(
    "hole",
    [
        ((2.0, 1.0), (1.4, 1.5), (1.0, 1.0), (1.4, 0.5), (2.0, 1.0)),
        ((1.0, 2.0), (0.9, 1.0), (1.4, 0.6), (1.8, 1.0), (1.0, 2.0)),
        ((2.0, 2.0), (1.0, 1.4), (1.4, 0.6), (2.0, 2.0)),
    ],
)
def test_shapefile_holes_touching_their_exterior_stay_holes(hole: Ring, tmp_path: Path) -> None:
    clockwise_square = SQUARE.exterior[::-1]
    path = write_shapefile(tmp_path / "area.zip", [clockwise_square, hole])
    [record] = ShapefileReader().read(path)
    assert record.attributes == {"NAME": "A"}
    assert [len(polygon.holes) for polygon in record.polygons] == [1]
    assert not record.polygons[0].contains(1.4, 1.0)
    assert record.polygons[0].contains(0.2, 0.2)


def test_polygon_rejects_open_rings() -> None:
    with pytest.raises(ValueError, match="first position"):
        _ = Polygon(((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)))


def test_area_shape_round_trips_through_bytes_and_geojson() -> None:
    shape = AreaShape((SQUARE, SQUARE))
    assert AreaShape.from_bytes(shape.to_bytes()) == shape
    ring = "[[0.0,0.0],[2.0,0.0],[2.0,2.0],[0.0,2.0],[0.0,0.0]]"
    assert shape.to_geojson() == (
        '{"type":"MultiPolygon","coordinates":[[' + ring + "],[" + ring + "]]}"
    )
    with pytest.raises(ValueError, match="truncated"):
        _ = AreaShape.from_bytes(shape.to_bytes()[:-8])


def written_polygons(shape: AreaShape) -> list[list[Ring]]:
    coordinates = shape.to_geojson_geometry()["coordinates"]
    assert isinstance(coordinates, list)
    return [
        [tuple((position[0], position[1]) for position in ring) for ring in polygon]
        for polygon in coordinates
    ]


def test_geojson_rings_follow_the_right_hand_rule() -> None:
    clockwise = SQUARE.exterior[::-1]
    hole = ((0.5, 0.5), (1.0, 0.5), (1.0, 1.0), (0.5, 1.0), (0.5, 0.5))
    shape = AreaShape((Polygon(clockwise, (hole,)),))
    assert written_polygons(shape) == [[SQUARE.exterior, hole[::-1]]]
    assert AreaShape.from_bytes(shape.to_bytes()) == shape


def test_census_boundaries_are_written_counterclockwise() -> None:
    for area in CensusBoundaryReader().read(CENSUS_BOUNDARY):
        for rings in written_polygons(area.shape):
            assert not Polygon.is_clockwise(rings[0])
            assert all(Polygon.is_clockwise(ring) for ring in rings[1:])


def test_census_boundary_reader_reads_every_area() -> None:
    areas = CensusBoundaryReader().read(CENSUS_BOUNDARY)
    addresses = {area.address for area in areas}
    assert "東京都千代田区丸の内一丁目" in addresses
    assert all(area.address.endswith(area.town_name) for area in areas)
    assert len(areas) == len({area.key_code for area in areas})


def test_registry_map_reader_projects_public_coordinates_only() -> None:
    parcels = RegistryMapReader().read(REGISTRY_MAP)
    assert [parcel.lot_text for parcel in parcels] == ["１２３－４", "地区外-1"]
    assert parcels[0].shape.contains(139.5321, 35.8362)
    assert RegistryMapReader().read(LOCAL_REGISTRY_MAP) == []


def test_registry_map_reader_follows_curves_drawn_backward() -> None:
    parcel = RegistryMapReader().read(REGISTRY_MAP)[0]
    ring = parcel.shape.polygons[0].exterior
    # The third side of the 20 m square is stored from its end to its start.
    assert len(ring) == 5
    assert ring[0] == ring[-1]
    (west, south), (east, _), (_, north) = ring[:3]
    corners = ((west, south), (east, south), (east, north), (west, north))
    for position, corner in zip(ring, corners, strict=False):
        assert position == pytest.approx(corner, abs=1e-5)


def test_registry_map_reader_reads_nested_archives(tmp_path: Path) -> None:
    inner = tmp_path / "11324-0302-1.zip"
    with zipfile.ZipFile(inner, "w") as archive:
        archive.write(REGISTRY_MAP, REGISTRY_MAP.name)
        archive.write(LOCAL_REGISTRY_MAP, LOCAL_REGISTRY_MAP.name)
    outer = tmp_path / "11324-0302-2026.zip"
    with zipfile.ZipFile(outer, "w") as archive:
        archive.write(inner, inner.name)
    assert len(RegistryMapReader().read(outer)) == 2


def test_registry_map_reader_rejects_a_broken_inner_archive(tmp_path: Path) -> None:
    outer = tmp_path / "11324-0302-2026.zip"
    with zipfile.ZipFile(outer, "w") as archive:
        archive.writestr("11324-0302-1.zip", b"<html>maintenance</html>")
    with pytest.raises(BoundaryFormatError, match="not a valid archive"):
        _ = RegistryMapReader().read(outer)


def test_import_of_several_files_is_atomic(
    area_importer: AreaImporter, importer: RegistryImporter, tmp_path: Path
) -> None:
    broken = tmp_path / "11324-0303-2026.zip"
    with zipfile.ZipFile(broken, "w") as archive:
        archive.writestr("11324-0303-1.zip", b"<html>maintenance</html>")
    with pytest.raises(BoundaryFormatError):
        _ = area_importer.import_files([REGISTRY_MAP, broken], "113247")
    assert importer.database.areas.list_imports() == []
    assert not importer.database.areas.is_area_imported
    imports = area_importer.import_files([REGISTRY_MAP, LOCAL_REGISTRY_MAP], "113247")
    assert [item.source_name for item in importer.database.areas.list_imports()] == [
        item.source_name for item in imports
    ]


def test_import_matches_areas_to_registered_towns(area_importer: AreaImporter) -> None:
    census_import = area_importer.import_file(CENSUS_BOUNDARY, "131016")
    assert census_import.source is AreaSource.CENSUS_BOUNDARY
    assert census_import.stored_count == len(CensusBoundaryReader().read(CENSUS_BOUNDARY))
    assert census_import.stored_count - census_import.unmatched_count == 5
    map_import = area_importer.import_file(REGISTRY_MAP, "113247")
    assert (map_import.source, map_import.stored_count, map_import.unmatched_count) == (
        AreaSource.REGISTRY_MAP,
        1,
        1,
    )


def write_registry_map(path: Path, *, extra_parcels: str = "", shift: int = 0) -> Path:
    text = REGISTRY_MAP.read_text(encoding="utf-8")
    for northing in ("-18141", "-18121"):
        text = text.replace(f"<zmn:X>{northing}.000", f"<zmn:X>{int(northing) + shift}.000")
    _ = path.write_text(text.replace("</主題属性>", extra_parcels + "</主題属性>"), "utf-8")
    return path


def test_import_stores_parcels_under_their_koaza(
    area_importer: AreaImporter, importer: RegistryImporter, tmp_path: Path
) -> None:
    koaza_parcels = (
        '<筆 id="H3"><大字名>竹間沢</大字名><丁目名></丁目名><小字名>東</小字名>'
        + '<地番>１２３－４</地番><形状 idref="F2"/></筆>'
        + '<筆 id="H4"><大字名>竹間沢</大字名><丁目名></丁目名><小字名>西</小字名>'
        + '<地番>５</地番><形状 idref="F2"/></筆>'
    )
    path = write_registry_map(tmp_path / "koaza.xml", extra_parcels=koaza_parcels)
    assert [parcel.koaza_name for parcel in RegistryMapReader().read(path)] == [
        "",
        "",
        "東",
        "西",
    ]
    map_import = area_importer.import_file(path, "113247")
    assert (map_import.stored_count, map_import.unmatched_count) == (3, 1)
    areas = importer.database.areas
    oaza_parcel = areas.find_parcel(AddressCode.parse("113247-0001000-p123-4"))
    koaza_parcel = areas.find_parcel(AddressCode.parse("113247-0001001-p123-4"))
    unregistered_koaza_parcel = areas.find_parcel(AddressCode.parse("113247-0001000-p5"))
    assert oaza_parcel is not None
    assert len(oaza_parcel.polygons) == 1
    assert koaza_parcel is not None
    assert len(koaza_parcel.polygons) == 1
    assert unregistered_koaza_parcel is not None


def test_import_merges_the_shapes_of_a_parcel_drawn_twice(
    area_importer: AreaImporter, importer: RegistryImporter, tmp_path: Path
) -> None:
    shifted = write_registry_map(tmp_path / "shifted.xml", shift=100)
    second_surface = (
        '<筆 id="H3"><大字名>竹間沢</大字名><丁目名></丁目名>'
        + '<地番>１２３－４</地番><形状 idref="F2"/></筆>'
    )
    same_file = write_registry_map(tmp_path / "same.xml", extra_parcels=second_surface)
    _ = area_importer.import_files([REGISTRY_MAP, shifted, same_file], "113247")
    parcel = importer.database.areas.find_parcel(AddressCode.parse("113247-0001000-p123-4"))
    assert parcel is not None
    expected = {
        polygon
        for path in (REGISTRY_MAP, shifted)
        for polygon in RegistryMapReader().read(path)[0].shape.polygons
    }
    assert len(parcel.polygons) == 2
    assert set(parcel.polygons) == expected
    assert parcel.contains(139.5321, 35.8362)


def test_import_rejects_other_files(area_importer: AreaImporter) -> None:
    with pytest.raises(BoundaryFormatError):
        _ = area_importer.import_file(FIXTURE_DIRECTORY / "mt_town_sample.csv", "131016")


def test_find_area_falls_back_to_the_town(area_codec: AddressCodec) -> None:
    area = area_codec.find_area("千代田区丸の内1-2-3")
    assert str(area.located_code) == "131016-0011001"
    assert area.level is AddressLevel.TOWN
    assert not area.is_exact
    assert area.sources == frozenset({AreaSource.CENSUS_BOUNDARY})


def test_find_area_combines_the_towns_of_an_oaza_and_a_municipality(
    area_codec: AddressCodec,
) -> None:
    oaza = area_codec.find_area("千代田区丸の内")
    assert oaza.is_exact
    assert len(oaza.shape.polygons) == 3
    municipality = area_codec.find_area_code("131016")
    census_polygon_count = sum(
        len(area.shape.polygons) for area in CensusBoundaryReader().read(CENSUS_BOUNDARY)
    )
    assert len(municipality.shape.polygons) == census_polygon_count


def test_oaza_with_its_own_area_includes_the_areas_of_its_koaza(
    importer: RegistryImporter,
) -> None:
    koaza_square = Polygon(tuple((x + 2.0, y) for x, y in SQUARE.exterior))
    _ = importer.database.areas.save_census_areas(
        [
            CensusAreaRecord(
                key_code=key_code,
                lg_code="113247",
                name=name,
                shape=AreaShape((polygon,)),
                is_land=True,
                towns=frozenset({AddressCode.parse(town)}),
            )
            for key_code, name, polygon, town in (
                ("113240010", "竹間沢", SQUARE, "113247-0001000"),
                ("113240020", "竹間沢東", koaza_square, "113247-0001001"),
            )
        ]
    )
    codec = AddressCodec(importer.database)
    oaza = codec.find_area_code("113247-0001000")
    assert oaza.is_exact
    assert set(oaza.shape.polygons) == {SQUARE, koaza_square}
    assert codec.find_area_code("113247-0001001").shape.polygons == (koaza_square,)


def test_municipality_keeps_the_census_areas_matched_to_no_town(
    area_codec: AddressCodec,
) -> None:
    unmatched = next(
        area for area in CensusBoundaryReader().read(CENSUS_BOUNDARY) if area.town_name == "六番町"
    )
    municipality = area_codec.find_area_code("131016")
    assert all(polygon in municipality.shape.polygons for polygon in unmatched.shape.polygons)


def test_designated_city_is_made_of_its_wards_but_not_a_fallback_for_them(
    importer: RegistryImporter,
) -> None:
    _ = importer.database.areas.save_census_areas(
        [
            CensusAreaRecord(
                key_code="261041000",
                lg_code="261041",
                name="中京区",
                shape=AreaShape((SQUARE,)),
                is_land=True,
                towns=frozenset(),
            )
        ]
    )
    codec = AddressCodec(importer.database)
    city = codec.find_area_code("261009")
    assert city.is_exact
    assert city.shape.polygons == (SQUARE,)
    with pytest.raises(AreaNotFoundError):
        _ = codec.find_area_code("261050")


def test_find_area_of_a_parcel(area_codec: AddressCodec) -> None:
    area = area_codec.find_area("三芳町竹間沢123-4")
    assert area.is_exact
    assert area.sources == frozenset({AreaSource.REGISTRY_MAP})
    assert area.shape.contains(139.5321, 35.8362)


def test_find_area_of_a_prefecture_is_not_found(area_codec: AddressCodec) -> None:
    with pytest.raises(AreaNotFoundError):
        _ = area_codec.find_area_code("130001")


def test_find_area_requires_imported_shapes(codec: AddressCodec) -> None:
    with pytest.raises(DatasetNotImportedError):
        _ = codec.find_area("千代田区丸の内1")


def test_find_areas_at_lists_towns_then_parcels(area_codec: AddressCodec) -> None:
    towns = [str(area.code) for area in area_codec.find_areas_at(MARUNOUCHI_1)]
    assert towns == ["131016-0011001"]
    assert area_codec.find_areas_at(PARCEL_CENTER) == []
    parcels = area_codec.find_areas_at(PARCEL_CENTER, is_parcel_included=True)
    assert [str(area.code) for area in parcels] == ["113247-0001000-p123-4"]


@pytest.fixture
def boundary_mirror(tmp_path: Path) -> Path:
    """Build a mirror of e-Stat and the map catalog serving Chiyoda and Miyoshi."""
    root = tmp_path / "boundary_mirror"
    (root / "census").mkdir(parents=True)
    _ = (root / "census" / "13101.zip").write_bytes(CENSUS_BOUNDARY.read_bytes())
    with zipfile.ZipFile(root / "census" / "11324.zip", "w"):
        pass
    maps = root / "maps"
    maps.mkdir()
    with zipfile.ZipFile(maps / "11324-0302-2026.zip", "w") as archive:
        archive.write(REGISTRY_MAP, REGISTRY_MAP.name)
    catalog = root / "catalog"
    catalog.mkdir()
    resources = [
        {"name": "11324-0302-2025.zip", "url": (maps / "11324-0302-2025.zip").as_uri()},
        {"name": "11324-0302-2026.zip", "url": (maps / "11324-0302-2026.zip").as_uri()},
        {"name": "license.pdf", "url": (maps / "license.pdf").as_uri()},
    ]
    _ = (catalog / "11324.json").write_text(
        json.dumps({"result": {"results": [{"resources": resources}]}})
    )
    _ = (catalog / "13101.json").write_text(json.dumps({"result": {"results": []}}))
    return root


@pytest.fixture
def boundary_downloader(boundary_mirror: Path) -> BoundaryDownloader:
    """Provide a boundary downloader that reads from ``boundary_mirror``."""
    return BoundaryDownloader(
        census_url_template=boundary_mirror.as_uri() + "/census/{code}.zip",
        catalog_url_template=boundary_mirror.as_uri() + "/catalog/{code}.json",
    )


def test_boundary_downloader_skips_empty_archives(
    boundary_downloader: BoundaryDownloader, tmp_path: Path
) -> None:
    path = boundary_downloader.download_census_boundary("131016", tmp_path / "data")
    assert path == tmp_path / "data" / "census_boundary_131016.zip"
    assert boundary_downloader.download_census_boundary("113247", tmp_path / "data") is None
    assert boundary_downloader.download_census_boundary("016951", tmp_path / "data") is None


def test_boundary_downloader_rejects_a_page_instead_of_an_archive(
    boundary_downloader: BoundaryDownloader, boundary_mirror: Path, tmp_path: Path
) -> None:
    _ = (boundary_mirror / "census" / "11324.zip").write_text("<html>maintenance</html>")
    with pytest.raises(RegistryDownloadError, match="no ZIP archive"):
        _ = boundary_downloader.download_census_boundary("113247", tmp_path / "data")
    assert list((tmp_path / "data").iterdir()) == []


def test_boundary_downloader_picks_the_latest_map_of_each_office(
    boundary_downloader: BoundaryDownloader, tmp_path: Path
) -> None:
    urls = boundary_downloader.list_registry_map_urls("113247")
    assert [url.rsplit("/", 1)[-1] for url in urls] == ["11324-0302-2026.zip"]
    assert boundary_downloader.list_registry_map_urls("131016") == []
    paths = boundary_downloader.download_registry_maps("113247", tmp_path / "maps")
    assert [path.name for path in paths] == ["11324-0302-2026.zip"]


def test_boundary_downloader_reads_every_catalog_page(boundary_mirror: Path) -> None:
    maps = boundary_mirror / "maps"
    catalog = boundary_mirror / "catalog"
    pages = [
        {"name": "11324-0301-2024.zip", "url": (maps / "11324-0301-2024.zip").as_uri()},
        {"name": "11324-0302-2026.zip", "url": (maps / "11324-0302-2026.zip").as_uri()},
    ]
    for start, resource in enumerate(pages):
        name = "paged11324.json" if start == 0 else f"paged11324.json&start={start}"
        result = {"count": len(pages), "results": [{"resources": [resource]}]}
        _ = (catalog / name).write_text(json.dumps({"result": result}))
    _ = (catalog / "broken11324.json").write_text(json.dumps({"result": []}))
    downloader = BoundaryDownloader(catalog_url_template=catalog.as_uri() + "/paged{code}.json")
    with pytest.raises(RegistryDownloadError):
        _ = BoundaryDownloader(
            catalog_url_template=catalog.as_uri() + "/broken{code}.json"
        ).list_registry_map_urls("113247")
    urls = downloader.list_registry_map_urls("113247")
    assert [url.rsplit("/", 1)[-1] for url in urls] == [
        "11324-0301-2024.zip",
        "11324-0302-2026.zip",
    ]


def test_cache_adds_areas_on_demand(
    boundary_downloader: BoundaryDownloader, tmp_path: Path
) -> None:
    cache = DatabaseCache(tmp_path / "cache", RegistryDownloader(), boundary_downloader)
    cache.path.parent.mkdir()
    with RegistryImporter.open(cache.path) as importer:
        _ = importer.import_file(FIXTURE_DIRECTORY / "mt_town_sample.csv")
    with AddressCodec(AddressDatabase.open_read_only(cache.path), cache) as codec:
        assert codec.find_area("千代田区丸の内1-2-3").level is AddressLevel.TOWN
        parcel = codec.find_area_code(AddressCode.parse("113247-0001000-p123-4"))
        assert parcel.is_exact
    sources = {(area_import.source, area_import.lg_code) for area_import in imported_areas(cache)}
    assert sources == {
        (AreaSource.CENSUS_BOUNDARY, "131016"),
        (AreaSource.REGISTRY_MAP, "113247"),
    }
    cache.ensure_areas(["131016", "113247"], is_parcel_included=False)
    assert len(imported_areas(cache)) == 2


def imported_areas(cache: DatabaseCache) -> list[AreaImport]:
    with AddressDatabase.open_read_only(cache.path) as database:
        return database.areas.list_imports()


def test_area_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    database = str(tmp_path / "towns.sqlite3")
    cli = CommandLineInterface()
    town_master = str(FIXTURE_DIRECTORY / "mt_town_sample.csv")
    assert cli.run(["--database", database, "import", town_master]) == 0
    arguments = ["--database", database, "import-area", "--lg-code", "113247", str(REGISTRY_MAP)]
    assert cli.run(arguments) == 0
    arguments = ["--database", database, "import-area", "--lg-code", "131016", str(CENSUS_BOUNDARY)]
    assert cli.run(arguments) == 0
    _ = capsys.readouterr()
    assert cli.run(["--database", database, "area", "千代田区丸の内1-2-3"]) == 0
    fields = capsys.readouterr().out.rstrip("\n").split("\t")
    assert fields[:5] == [
        "千代田区丸の内1-2-3",
        "131016-0011001-2-3",
        "131016-0011001",
        "TOWN",
        "census_boundary",
    ]
    assert fields[5].startswith('{"type":"MultiPolygon"')
    assert cli.run(["--database", database, "areas-at", "35.8362,139.5321", "--parcels"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "35.8362,139.5321\t113247-0001000-p123-4\t埼玉県入間郡三芳町竹間沢123番地4"
        + "\tRESIDENCE\tregistry_map"
    ]
    assert cli.run(["--database", database, "areas-at", "35.8362,139.5321"]) == 1
    assert "No imported area shape" in capsys.readouterr().out
    assert cli.run(["--database", database, "info"]) == 0
    assert "census_boundary" in capsys.readouterr().out


def test_cache_records_registry_maps_only_when_every_archive_is_imported(
    boundary_downloader: BoundaryDownloader, boundary_mirror: Path, tmp_path: Path
) -> None:
    maps = boundary_mirror / "maps"
    broken = maps / "11324-0303-2026.zip"
    with zipfile.ZipFile(broken, "w") as archive:
        archive.writestr("11324-0303-1.zip", b"<html>maintenance</html>")
    catalog = boundary_mirror / "catalog" / "11324.json"
    resources = [
        {"name": name, "url": (maps / name).as_uri()}
        for name in ("11324-0302-2026.zip", "11324-0303-2026.zip")
    ]
    _ = catalog.write_text(json.dumps({"result": {"results": [{"resources": resources}]}}))
    cache = DatabaseCache(tmp_path / "cache", RegistryDownloader(), boundary_downloader)
    cache.path.parent.mkdir()
    with RegistryImporter.open(cache.path) as importer:
        _ = importer.import_file(FIXTURE_DIRECTORY / "mt_town_sample.csv")
    with pytest.raises(BoundaryFormatError):
        cache.ensure_areas(["113247"], is_parcel_included=True)
    assert imported_areas(cache) == []
    with zipfile.ZipFile(broken, "w") as archive:
        archive.write(LOCAL_REGISTRY_MAP, LOCAL_REGISTRY_MAP.name)
    cache.ensure_areas(["113247"], is_parcel_included=True)
    names = sorted(
        item.source_name for item in imported_areas(cache) if item.source is AreaSource.REGISTRY_MAP
    )
    assert names == ["11324-0302-2026.zip", "11324-0303-2026.zip"]
