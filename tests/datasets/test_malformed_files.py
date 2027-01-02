import struct
import zipfile
from pathlib import Path

import pytest

from address_codec_jp import AbrDataset, BoundaryFormatError, RegistryFormatError
from address_codec_jp.datasets.address_base_registry import AbrCsvFile
from address_codec_jp.datasets.boundaries import ShapefileReader
from address_codec_jp.frontends.cli import CommandLineInterface, ExitStatus
from tests.fixture_paths import FIXTURE_DIRECTORY, TOWN_MASTER

CENSUS_BOUNDARY: Path = FIXTURE_DIRECTORY / "areas" / "census_boundary_131016.zip"


def write_broken_archive(path: Path, source: Path) -> Path:
    """Write ``source`` into a stored ZIP archive, then corrupt its data so the CRC fails."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.write(source, "data.csv")
    content = bytearray(path.read_bytes())
    data_start = content.index(source.read_bytes()[:64])
    content[data_start + len(source.read_bytes()) - 3] ^= 0x01
    _ = path.write_bytes(bytes(content))
    return path


def write_non_utf8_csv(path: Path) -> Path:
    text = TOWN_MASTER.read_text(encoding="utf-8-sig")
    _ = path.write_bytes(text.encode("cp932"))
    return path


def test_broken_registry_archive_is_a_format_error(tmp_path: Path) -> None:
    archive = write_broken_archive(tmp_path / "town.csv.zip", TOWN_MASTER)
    with pytest.raises(RegistryFormatError, match="broken ZIP"):
        _ = list(AbrCsvFile(archive).read_records(AbrDataset.TOWN))


def test_non_utf8_registry_csv_is_a_format_error(tmp_path: Path) -> None:
    plain = write_non_utf8_csv(tmp_path / "town.csv")
    with pytest.raises(RegistryFormatError, match="UTF-8"):
        _ = list(AbrCsvFile(plain).read_records(AbrDataset.TOWN))
    archive = tmp_path / "town.csv.zip"
    with zipfile.ZipFile(archive, "w") as writer:
        writer.write(plain, "data.csv")
    with pytest.raises(RegistryFormatError, match="UTF-8"):
        _ = list(AbrCsvFile(archive).read_records(AbrDataset.TOWN))


@pytest.mark.parametrize("is_archive_broken", [True, False])
def test_cli_import_of_a_malformed_file_exits_with_a_fatal_status(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], *, is_archive_broken: bool
) -> None:
    source = (
        write_broken_archive(tmp_path / "town.csv.zip", TOWN_MASTER)
        if is_archive_broken
        else write_non_utf8_csv(tmp_path / "town.csv")
    )
    arguments = ["--database", str(tmp_path / "towns.sqlite3"), "import", str(source)]
    assert CommandLineInterface().run(arguments) == ExitStatus.FATAL_ERROR
    error = capsys.readouterr().err
    assert error.startswith("ERROR: ")
    assert "Traceback" not in error


def test_shapefile_with_an_undecodable_attribute_table_is_a_format_error(tmp_path: Path) -> None:
    archive_path = tmp_path / "boundary.zip"
    with (
        zipfile.ZipFile(CENSUS_BOUNDARY) as source,
        zipfile.ZipFile(archive_path, "w") as target,
    ):
        for name in source.namelist():
            data = source.read(name)
            if name.lower().endswith(".dbf"):
                table = bytearray(data)
                table[32] = 0xFF
                data = bytes(table)
            target.writestr(name, data)
    with pytest.raises(BoundaryFormatError, match="malformed shapefile"):
        _ = ShapefileReader().read(archive_path)


def test_empty_registry_files_are_format_errors(tmp_path: Path) -> None:
    empty = tmp_path / "empty.csv"
    empty.touch()
    with pytest.raises(RegistryFormatError, match="is empty"):
        _ = AbrCsvFile(empty).detect_dataset()
    with pytest.raises(RegistryFormatError, match="is empty"):
        _ = list(AbrCsvFile(empty).read_records(AbrDataset.TOWN))
    archive = tmp_path / "town.csv.zip"
    with zipfile.ZipFile(archive, "w") as writer:
        writer.writestr("readme.txt", "no data")
    with pytest.raises(RegistryFormatError, match="No CSV file"):
        _ = AbrCsvFile(archive).detect_dataset()


def test_registry_rows_must_be_complete(tmp_path: Path) -> None:
    path = tmp_path / "points.csv"
    _ = path.write_text("lg_code,rep_lon,rep_lat,rep_srid\n131016,139.7,35.6,6668\n131024,139.7\n")
    records = AbrCsvFile(path).read_records(AbrDataset.MUNICIPALITY_POSITION)
    assert next(records).number == 2
    with pytest.raises(RegistryFormatError, match="Row 3 has 2 columns, expected 4"):
        _ = next(records)
    with pytest.raises(RegistryFormatError, match=r"lacks required columns.*machiaza_id"):
        _ = list(AbrCsvFile(path).read_records(AbrDataset.TOWN_POSITION))


def test_area_points_are_told_apart_by_their_first_row() -> None:
    header = ["rep_lon", "rep_lat", "rep_srid", "lg_code"]
    point = ["139.7", "35.6", "6668"]
    assert AbrDataset.detect(header, [*point, "130001"]) is AbrDataset.PREFECTURE_POSITION
    assert AbrDataset.detect(header, [*point, "131016"]) is AbrDataset.MUNICIPALITY_POSITION
    # A leading zero is lost when a spreadsheet saves the file.
    assert AbrDataset.detect(header, [*point, "10006"]) is AbrDataset.PREFECTURE_POSITION
    for first_row in (None, [], point):
        with pytest.raises(RegistryFormatError, match="needs a data row"):
            _ = AbrDataset.detect(header, first_row)
    with pytest.raises(RegistryFormatError, match="Not a dataset"):
        _ = AbrDataset.detect(["name"], None)


def rewrite_boundary(path: Path, suffix: str, data: bytes | None) -> Path:
    """Copy the census boundary with the member of ``suffix`` replaced, or left out for None."""
    with zipfile.ZipFile(CENSUS_BOUNDARY) as source, zipfile.ZipFile(path, "w") as target:
        for name in source.namelist():
            if not name.lower().endswith(suffix):
                target.writestr(name, source.read(name))
            elif data is not None:
                target.writestr(name, data)
    return path


def read_member(suffix: str) -> bytes:
    with zipfile.ZipFile(CENSUS_BOUNDARY) as source:
        (name,) = [name for name in source.namelist() if name.lower().endswith(suffix)]
        return source.read(name)


@pytest.mark.parametrize(
    ("suffix", "data", "message"),
    [
        (".shp", None, "one .shp file, found 0"),
        (".shp", bytes(104), "inside a record header"),
        (".shp", bytes(100) + struct.pack(">2i", 1, 50) + bytes(8), "inside a record"),
        (".shp", bytes(100) + struct.pack(">2i", 1, 2) + struct.pack("<i", 1), "shape type 1"),
        (".shp", bytes(100), "0 shapes but"),
        (".dbf", bytes(31), "truncated attribute table"),
        (".dbf", struct.pack("<4xIHH20x", 1, 33, 2) + b"\r", "truncated attribute row"),
    ],
)
def test_malformed_shapefiles_are_format_errors(
    tmp_path: Path, suffix: str, data: bytes | None, message: str
) -> None:
    path = rewrite_boundary(tmp_path / "boundary.zip", suffix, data)
    with pytest.raises(BoundaryFormatError, match=message):
        _ = ShapefileReader().read(path)


def test_truncated_shapefiles_are_format_errors(tmp_path: Path) -> None:
    for suffix, message in ((".shp", "inside a record"), (".dbf", "truncated attribute row")):
        path = rewrite_boundary(tmp_path / "boundary.zip", suffix, read_member(suffix)[:-8])
        with pytest.raises(BoundaryFormatError, match=message):
            _ = ShapefileReader().read(path)


def test_shapefile_that_is_no_archive_is_a_format_error(tmp_path: Path) -> None:
    path = tmp_path / "boundary.zip"
    _ = path.write_bytes(b"not an archive")
    with pytest.raises(BoundaryFormatError, match="not a valid shapefile archive"):
        _ = ShapefileReader().read(path)


def test_null_shapes_have_no_polygon(tmp_path: Path) -> None:
    path = tmp_path / "boundary.zip"
    with zipfile.ZipFile(path, "w") as archive:
        null_shape = struct.pack(">2i", 1, 2) + struct.pack("<i", 0)
        archive.writestr("area.shp", bytes(100) + null_shape)
        archive.writestr("area.dbf", struct.pack("<4xIHH20x", 1, 33, 1) + b"\r" + b" ")
    (record,) = ShapefileReader().read(path)
    assert record.polygons == ()
