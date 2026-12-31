import logging
import math
import os
import shutil
import sqlite3
import threading
import weakref
from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar, Self

import platformdirs
from progress_bar import ProgressBarSource

from address_codec_jp.address import AddressCode, DesignatedCity, Prefecture
from address_codec_jp.database.cache.area_target import AreaTarget
from address_codec_jp.database.cache.directory import CacheDirectory
from address_codec_jp.database.cache.file_signature import DatabaseFileSignature
from address_codec_jp.database.cache.loader import CacheLoader
from address_codec_jp.database.cache.opened_database import OpenedDatabase
from address_codec_jp.database.cache.status import CacheStatus
from address_codec_jp.database.storage import AddressDatabase, AreaImport
from address_codec_jp.datasets.address_base_registry import DistributionScope
from address_codec_jp.datasets.download import (
    BoundaryDownloader,
    DistributedFile,
    RegistryDownloader,
)
from address_codec_jp.errors import (
    BoundaryFormatError,
    DatasetNotImportedError,
    RegistryFormatError,
    UnsupportedDatabaseError,
)
from address_codec_jp.results import AreaSource

_LOGGER: logging.Logger = logging.getLogger(__name__)


class DatabaseCache:
    """
    Address database built on first use from the registry download site.

    The database is first built with the nationwide town master and the representative
    points of all prefectures, municipalities, and towns. Blocks, residences, and land
    parcels are added by ``ensure_lots`` when an area needs them, from the residence
    indication and land parcel files of its municipality, and town boundaries and land
    parcel maps by ``ensure_areas``. ``prepare`` adds them ahead of time, e.g. while
    building a container image, and with ``is_download_allowed=False`` nothing is
    downloaded on use, so that a service answers from what was prepared and never waits
    for the network.

    Each schema version has its own file, so a new version of the library builds a new
    database instead of failing on an old one; the files of older versions are removed
    when a new one is built. The database is built in a temporary directory and moved
    into place when complete, so an interrupted build never leaves a partial database.
    Writes are serialized across processes by a lock file in the directory, so that the
    workers of a server can share one cache. Progress is logged to the
    ``address_codec_jp.database.cache`` loggers at INFO level, and shown as bars on a
    display when one is given.

    A codec opens its database with ``open_database``, which remembers the file for the
    thread. When that file has been replaced or removed since, ``ensure_lots`` and
    ``ensure_areas`` in that thread raise ``DatabaseReplacedError`` instead of adding
    data to a file the codec does not read; without downloads they leave the codec on
    the file it opened.

    Parameters
    ----------
    directory : Path
        Directory that holds the database.
    downloader : RegistryDownloader
        Downloader of the registry files.
    boundary_downloader : BoundaryDownloader
        Downloader of the census boundaries and registry maps.
    is_download_allowed : bool
        Whether ``ensure``, ``ensure_lots``, and ``ensure_areas`` may download. When not,
        a missing database raises ``DatasetNotImportedError`` and missing points and
        shapes are left out, so that lookups fall back to the enclosing areas.
    max_age : timedelta | None
        Age after which ``ensure`` refreshes the database before its first use by this
        cache, or ``None`` to keep it until ``refresh`` is called. A refresh that fails
        to download, read, or write the data is logged as a warning and the current
        database stays in use.
    progress : ProgressBarSource | None
        Display that gets a bar for each download and import step, such as a
        ``progress_bar.ProgressBarGroup`` open for the run of a command, or ``None`` to
        show none.
    busy_timeout_seconds : float
        Longest wait of a read by ``open_database`` and ``describe`` while another
        process writes the database, after which ``sqlite3.OperationalError`` is raised.

    Raises
    ------
    ValueError
        If ``max_age`` is not positive, or is given while downloads are not allowed, or
        ``busy_timeout_seconds`` is negative or not finite.

    Examples
    --------
    Prepare Tokyo while building an image, then serve without downloads:

    >>> DatabaseCache.default().prepare(prefecture_codes=["13"])  # doctest: +SKIP
    >>> cache = DatabaseCache.default(is_download_allowed=False)  # doctest: +SKIP
    >>> with AddressCodec.open(cache=cache) as codec:  # doctest: +SKIP
    ...     codec.locate("千代田区丸の内1-9-1")
    """

    DIRECTORY_VARIABLE: ClassVar[str] = "ADDRESS_CODEC_JP_CACHE_DIR"
    BASE_URL_VARIABLE: ClassVar[str] = "ADDRESS_CODEC_JP_BASE_URL"
    CENSUS_URL_VARIABLE: ClassVar[str] = "ADDRESS_CODEC_JP_CENSUS_URL"
    CATALOG_URL_VARIABLE: ClassVar[str] = "ADDRESS_CODEC_JP_CATALOG_URL"
    _APPLICATION_NAME: ClassVar[str] = "address-codec-jp"

    def __init__(
        self,
        directory: Path,
        downloader: RegistryDownloader,
        boundary_downloader: BoundaryDownloader,
        *,
        is_download_allowed: bool = True,
        max_age: timedelta | None = None,
        progress: ProgressBarSource | None = None,
        busy_timeout_seconds: float = AddressDatabase.BUSY_TIMEOUT_SECONDS,
    ) -> None:
        if not math.isfinite(busy_timeout_seconds) or busy_timeout_seconds < 0:
            raise ValueError(
                f"busy_timeout_seconds must be finite and not negative, got {busy_timeout_seconds}."
            )
        if max_age is not None and max_age <= timedelta(0):
            raise ValueError(f"max_age must be positive, got {max_age}.")
        if max_age is not None and not is_download_allowed:
            raise ValueError(
                "max_age requires downloads, but is_download_allowed is False; refresh the "
                + "cache where downloads are allowed instead."
            )
        self._directory: CacheDirectory = CacheDirectory(directory)
        self._loader: CacheLoader = CacheLoader(
            self._directory, downloader, boundary_downloader, progress
        )
        self._is_download_allowed: bool = is_download_allowed
        self._max_age: timedelta | None = max_age
        self._busy_timeout_seconds: float = busy_timeout_seconds
        self._is_age_checked: bool = False
        self._opened_databases: dict[int, OpenedDatabase] = {}
        self._opened_lock: threading.Lock = threading.Lock()

    @classmethod
    def default(
        cls,
        *,
        directory: Path | None = None,
        is_download_allowed: bool = True,
        max_age: timedelta | None = None,
        progress: ProgressBarSource | None = None,
        busy_timeout_seconds: float = AddressDatabase.BUSY_TIMEOUT_SECONDS,
    ) -> Self:
        """
        Create the cache in the configured directory, downloading from the official sites.

        ``ADDRESS_CODEC_JP_CACHE_DIR`` names the directory when ``directory`` is not
        given, the user cache directory of the platform by default.
        ``ADDRESS_CODEC_JP_BASE_URL`` names the registry download site or a mirror, and
        ``ADDRESS_CODEC_JP_CENSUS_URL`` and ``ADDRESS_CODEC_JP_CATALOG_URL`` replace the
        URL templates of ``BoundaryDownloader``.

        Parameters
        ----------
        directory : Path | None
            Directory of the cache, or ``None`` for the configured one.
        is_download_allowed : bool
            Whether data may be downloaded on use.
        max_age : timedelta | None
            Age after which the database is refreshed on first use, or ``None``.
        progress : ProgressBarSource | None
            Display that gets the bars of downloads and imports, or ``None``.
        busy_timeout_seconds : float
            Longest wait of a read while another process writes the database.

        Returns
        -------
        Self
            Cache in the directory.

        Raises
        ------
        ValueError
            If ``max_age`` is not positive, or is given while downloads are not allowed,
            or ``busy_timeout_seconds`` is negative or not finite.
        """
        configured_directory = os.environ.get(cls.DIRECTORY_VARIABLE, "")
        if directory is not None:
            cache_directory = directory
        elif configured_directory:
            cache_directory = Path(configured_directory)
        else:
            cache_directory = platformdirs.user_cache_path(cls._APPLICATION_NAME)
        base_url = os.environ.get(cls.BASE_URL_VARIABLE, "") or RegistryDownloader.DEFAULT_BASE_URL
        census_url = (
            os.environ.get(cls.CENSUS_URL_VARIABLE, "")
            or BoundaryDownloader.DEFAULT_CENSUS_URL_TEMPLATE
        )
        catalog_url = (
            os.environ.get(cls.CATALOG_URL_VARIABLE, "")
            or BoundaryDownloader.DEFAULT_CATALOG_URL_TEMPLATE
        )
        return cls(
            cache_directory,
            RegistryDownloader(base_url),
            BoundaryDownloader(census_url, catalog_url),
            is_download_allowed=is_download_allowed,
            max_age=max_age,
            progress=progress,
            busy_timeout_seconds=busy_timeout_seconds,
        )

    @property
    def path(self) -> Path:
        """
        Path of the database of the current schema version.

        Returns
        -------
        Path
            File such as ``towns-v6.sqlite3`` in the cache directory.
        """
        return self._directory.database_path

    @property
    def is_built(self) -> bool:
        """
        Tell whether the database has been built.

        Returns
        -------
        bool
            ``True`` when the database file exists.
        """
        return self.path.is_file()

    @property
    def is_download_allowed(self) -> bool:
        """
        Tell whether data may be downloaded on use.

        Returns
        -------
        bool
            The value given at construction.
        """
        return self._is_download_allowed

    def ensure(self) -> Path:
        """
        Build the database unless it has been built, and refresh it once when too old.

        Returns
        -------
        Path
            Path of the database.

        Raises
        ------
        DatasetNotImportedError
            If the database has not been built and downloads are not allowed.
        RegistryDownloadError
            If a registry file cannot be downloaded while building.
        """
        if not self.is_built:
            if not self._is_download_allowed:
                raise DatasetNotImportedError(
                    f"The address database {self.path} has not been built and downloads "
                    + "are not allowed; call DatabaseCache.prepare first."
                )
            self._loader.build()
        elif not self._is_age_checked:
            self._is_age_checked = True
            if self._is_download_allowed and self._is_expired():
                self._refresh_expired()
        return self.path

    def open_database(self) -> AddressDatabase:
        """
        Build the database if needed and open it read-only for a codec in this thread.

        The file is remembered for the thread until the database is closed, so that
        ``ensure_lots`` and ``ensure_areas`` notice when it has been replaced or removed.

        Returns
        -------
        AddressDatabase
            Read-only database.

        Raises
        ------
        DatasetNotImportedError
            If the database has not been built and downloads are not allowed.
        RegistryDownloadError
            If a registry file cannot be downloaded while building.
        FileNotFoundError
            If the database was removed by another process while being opened.
        UnsupportedDatabaseError
            If the file is not a database of this version of the library.
        """
        path = self.ensure()
        signature = DatabaseFileSignature.from_path(path)
        if signature is None:
            raise FileNotFoundError(f"Address database not found: {path}.")
        database = AddressDatabase.open_read_only(
            path, busy_timeout_seconds=self._busy_timeout_seconds
        )
        with self._opened_lock:
            self._opened_databases[threading.get_ident()] = OpenedDatabase(
                weakref.ref(database), signature
            )
        return database

    @contextmanager
    def locked_for_import(self) -> Generator[Path]:
        """
        Build the database if needed and hold the write lock of the cache around imports.

        Use it to import files of your own into the cache with ``RegistryImporter`` or
        ``AreaImporter``, so that the import does not interleave with the writes of other
        caches on the directory, in this or other processes. What the cache remembers
        about the imported files is forgotten afterwards, so that it reads them again.

        Yields
        ------
        Path
            Path of the database to import into while the lock is held.

        Raises
        ------
        DatasetNotImportedError
            If the database has not been built and downloads are not allowed.
        RegistryDownloadError
            If a registry file cannot be downloaded while building.
        """
        with self._directory.locked():
            path = self.ensure()
            try:
                yield path
            finally:
                self._loader.reset()

    def ensure_lots(self, lg_codes: Iterable[str]) -> None:
        """
        Add the blocks, residences, and land parcels of some areas unless already added.

        Nothing is downloaded when downloads are not allowed. In a thread whose codec
        was opened by ``open_database``, the database is neither built nor refreshed.

        Parameters
        ----------
        lg_codes : Iterable[str]
            Six-digit local government codes; prefecture codes are skipped, and the
            files of a municipality that the site does not distribute are skipped too.

        Raises
        ------
        ValueError
            If a code is malformed.
        DatasetNotImportedError
            If the database has not been built and downloads are not allowed.
        DatabaseReplacedError
            If downloads are allowed and the database opened in this thread by
            ``open_database`` has been replaced or removed.
        RegistryDownloadError
            If a registry file cannot be downloaded.
        """
        opened_file = self._prepare_use()
        if self._is_download_allowed:
            self._loader.add_registry_files(self._loader.plan_lots(lg_codes), opened_file)

    def ensure_areas(self, lg_codes: Iterable[str], *, is_parcel_included: bool) -> None:
        """
        Add the town boundaries, and optionally the land parcel maps, of municipalities.

        Nothing is downloaded when downloads are not allowed. In a thread whose codec
        was opened by ``open_database``, the database is neither built nor refreshed.

        Parameters
        ----------
        lg_codes : Iterable[str]
            Six-digit local government codes; prefecture codes are skipped.
        is_parcel_included : bool
            Whether the land parcel maps are added besides the town boundaries.

        Raises
        ------
        ValueError
            If a code is malformed.
        DatasetNotImportedError
            If the database has not been built and downloads are not allowed.
        DatabaseReplacedError
            If downloads are allowed and the database opened in this thread by
            ``open_database`` has been replaced or removed.
        RegistryDownloadError
            If a file cannot be downloaded.
        BoundaryFormatError
            If a downloaded file is malformed.
        """
        opened_file = self._prepare_use()
        if self._is_download_allowed:
            self._loader.add_areas(
                self._loader.plan_areas(lg_codes, is_parcel_included=is_parcel_included),
                opened_file,
            )

    def prepare(
        self,
        prefecture_codes: Sequence[str] = (),
        municipality_codes: Sequence[str] = (),
        *,
        is_area_included: bool = True,
        is_parcel_included: bool = False,
    ) -> None:
        """
        Download the data of whole prefectures or municipalities ahead of use.

        Builds the database if needed and adds the blocks, residences, and land parcel
        points of every municipality of the areas, and optionally their shapes. Downloads
        happen even when they are not allowed on use.

        Parameters
        ----------
        prefecture_codes : Sequence[str]
            Two-digit codes of prefectures whose municipalities are prepared.
        municipality_codes : Sequence[str]
            Six-digit local government codes of further municipalities. A designated
            city prepares all its wards.
        is_area_included : bool
            Whether the census town boundaries are added.
        is_parcel_included : bool
            Whether the registry maps are added; they are large compared with the points.

        Raises
        ------
        ValueError
            If a code is malformed.
        RegistryDownloadError
            If a file cannot be downloaded.
        BoundaryFormatError
            If a downloaded area file is malformed.
        """
        for prefecture_code in prefecture_codes:
            if not Prefecture.is_code(prefecture_code):
                raise ValueError(f"Prefecture code must be 01 to 47, got {prefecture_code!r}.")
        lg_codes = [AddressCode(lg_code=code).lg_code for code in municipality_codes]
        if not self.is_built:
            self._loader.build()
        database_path = self.path
        with AddressDatabase.open_read_only(database_path) as database:
            lg_codes = [
                ward_code
                for lg_code in lg_codes
                for ward_code in (
                    [ward.lg_code for ward in database.towns.list_wards(lg_code)]
                    if DesignatedCity.is_code(lg_code)
                    else [lg_code]
                )
            ]
            lg_codes.extend(
                municipality.lg_code
                for municipality in database.towns.list_municipalities()
                if municipality.lg_code[:2] in prefecture_codes
            )
        _LOGGER.info("Preparing %d municipalities in %s.", len(set(lg_codes)), database_path)
        self._loader.add_registry_files(self._loader.plan_lots(lg_codes))
        if is_area_included or is_parcel_included:
            self._loader.add_areas(
                [
                    target
                    for target in self._loader.plan_areas(
                        lg_codes, is_parcel_included=is_parcel_included
                    )
                    if is_area_included or target.source is AreaSource.REGISTRY_MAP
                ]
            )

    def describe(self) -> CacheStatus:
        """
        Summarize what the database holds.

        Returns
        -------
        CacheStatus
            Path, size, build time, the municipalities added on demand, and obsolete
            files.
        """
        obsolete_paths = tuple(self._directory.list_obsolete())
        if not self.is_built:
            return CacheStatus(
                path=self.path,
                is_built=False,
                size_bytes=0,
                built_at=None,
                registry_file_count=0,
                lot_municipality_codes=(),
                boundary_municipality_codes=(),
                parcel_map_municipality_codes=(),
                obsolete_paths=obsolete_paths,
            )
        with AddressDatabase.open_read_only(
            self.path, busy_timeout_seconds=self._busy_timeout_seconds
        ) as database:
            dataset_imports = database.imports.list_all()
            area_imports = database.areas.list_imports()
        lot_codes = {
            registry_file.area_code
            for registry_file in (
                DistributedFile.from_file_name(item.source_name) for item in dataset_imports
            )
            if registry_file is not None
            and registry_file.area_code is not None
            and registry_file.scope is DistributionScope.MUNICIPALITY
        }
        return CacheStatus(
            path=self.path,
            is_built=True,
            size_bytes=self.path.stat().st_size,
            built_at=min((item.imported_at for item in dataset_imports), default=None),
            registry_file_count=len(dataset_imports),
            lot_municipality_codes=tuple(sorted(lot_codes)),
            boundary_municipality_codes=self._area_codes(area_imports, AreaSource.CENSUS_BOUNDARY),
            parcel_map_municipality_codes=self._area_codes(area_imports, AreaSource.REGISTRY_MAP),
            obsolete_paths=obsolete_paths,
        )

    def refresh(self) -> None:
        """
        Download again everything the database holds and replace it when complete.

        The town master and town points are rebuilt, and the registry files and area
        shapes of every municipality added so far are added again, so that the cache
        follows the latest releases. Downloads happen even when they are not allowed on
        use. The current database stays in use until the new one is complete; codecs
        opened before keep reading the old one until they are closed.

        Raises
        ------
        RegistryDownloadError
            If a file cannot be downloaded; the current database is kept then.
        RegistryFormatError
            If a downloaded registry file is malformed; the current database is kept then.
        BoundaryFormatError
            If a downloaded area file is malformed; the current database is kept then.
        """
        with self._directory.locked():
            if not self.is_built:
                self._loader.build()
                return
            _LOGGER.info("Refreshing %s.", self.path)
            with AddressDatabase.open_read_only(self.path) as database:
                registry_files = [
                    DistributedFile.from_file_name(item.source_name)
                    for item in database.imports.list_all()
                ]
                area_targets = sorted(
                    {
                        AreaTarget(item.source, item.lg_code)
                        for item in database.areas.list_imports()
                    },
                    key=lambda target: (target.source.value, target.lg_code),
                )
            staging_directory = self._directory.make_working_directory()
            try:
                staging = self._loader.with_directory(CacheDirectory(staging_directory))
                staging.build()
                staging.add_registry_files(
                    [
                        registry_file
                        for registry_file in registry_files
                        if registry_file is not None and not staging.is_town_level(registry_file)
                    ]
                )
                staging.add_areas(area_targets)
                _ = staging.directory.database_path.replace(self.path)
            finally:
                shutil.rmtree(staging_directory, ignore_errors=True)
            self._loader.reset()
            _LOGGER.info("Refreshed %s.", self.path)

    def clear(self) -> list[Path]:
        """
        Delete the database and the obsolete files of the cache directory.

        Returns
        -------
        list[Path]
            Deleted files and directories.
        """
        if not self._directory.root.is_dir():
            return []
        with self._directory.locked():
            removed = [*self._directory.remove_obsolete(), *self._directory.remove_database()]
            self._loader.reset()
        return removed

    def remove_obsolete(self) -> list[Path]:
        """
        Delete databases of older schema versions and leftovers of interrupted builds.

        Working directories younger than ``CacheDirectory.STALE_WORKING_SECONDS`` are
        kept, because another process may still be building in them, and so are
        databases of newer schema versions, which a newer library may be using.

        Returns
        -------
        list[Path]
            Deleted files and directories.
        """
        return self._directory.remove_obsolete()

    def _is_expired(self) -> bool:
        if self._max_age is None:
            return False
        with AddressDatabase.open_read_only(self.path) as database:
            imported_times = [item.imported_at for item in database.imports.list_all()]
        built_at = min(imported_times, default=None)
        return built_at is None or datetime.now(UTC) - built_at > self._max_age

    def _refresh_expired(self) -> None:
        try:
            self.refresh()
        except (
            OSError,
            sqlite3.OperationalError,
            BoundaryFormatError,
            RegistryFormatError,
            UnsupportedDatabaseError,
        ) as error:
            _LOGGER.warning("Could not refresh %s; using it as it is: %s", self.path, error)

    def _prepare_use(self) -> DatabaseFileSignature | None:
        with self._opened_lock:
            opened = self._opened_databases.get(threading.get_ident())
            if opened is not None and not opened.is_open:
                del self._opened_databases[threading.get_ident()]
                opened = None
        if opened is None:
            _ = self.ensure()
            return None
        return opened.signature

    def _area_codes(self, area_imports: list[AreaImport], source: AreaSource) -> tuple[str, ...]:
        return tuple(sorted({item.lg_code for item in area_imports if item.source is source}))
