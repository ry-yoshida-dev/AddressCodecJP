from typing import ClassVar

from address_codec_jp.address import Address, LotNumber, LotSystem, Municipality, Town
from address_codec_jp.errors import ReadingNotFoundError
from address_codec_jp.text.formatting.address_format import AddressFormat
from address_codec_jp.text.formatting.digit_width import DigitWidth
from address_codec_jp.text.formatting.lot_style import LotStyle
from address_codec_jp.text.formatting.name_script import NameScript
from address_codec_jp.text.formatting.numeral_style import NumeralStyle
from address_codec_jp.text.normalization import KanjiNumeralConverter


class AddressFormatter:
    """
    Renderer of prefectures, municipalities, and towns as address text.

    A street direction of Kyoto (``Town.is_street_direction``) is written before the oaza
    name, as addresses in Kyoto are written (``烏丸通塩小路下る東塩小路町``); other koaza
    follow the oaza and chome.
    """

    _FULL_WIDTH_TABLE: ClassVar[dict[int, int]] = str.maketrans(
        "0123456789-", "０１２３４５６７８９－"
    )
    _HALF_WIDTH_TABLE: ClassVar[dict[int, int]] = str.maketrans(
        "０１２３４５６７８９", "0123456789"
    )
    _SHORT_CHOME_MARKER: ClassVar[str] = "丁"

    def format(self, address: Address, address_format: AddressFormat) -> str:
        """
        Render an address.

        Parameters
        ----------
        address : Address
            Address to render.
        address_format : AddressFormat
            Output format. A prefecture alone is written even when the format excludes
            the prefecture, and the postal code is written only for towns.

        Returns
        -------
        str
            Address text such as ``東京都台東区浅草橋1丁目2番3号``.

        Raises
        ------
        ReadingNotFoundError
            If katakana is requested and the registry has no reading of a name.
        """
        if address.town is not None:
            town = address.town
            text = (
                self._postal_code_text(town, address_format)
                + self._municipality_text(town.municipality, address_format)
                + (self._koaza_text(town, address_format) if town.is_street_direction else "")
                + self._name(town.oaza_name, town.oaza_kana, address_format)
                + self._format_numbers(town, address.lot, address_format)
            )
        elif address.municipality is not None:
            text = self._municipality_text(address.municipality, address_format)
        else:
            text = self._name(address.prefecture.name, address.prefecture.kana, address_format)
        return self._apply_width(text, address_format)

    def _postal_code_text(self, town: Town, address_format: AddressFormat) -> str:
        match town.postal_codes:
            case (postal_code,) if address_format.is_postal_code_included:
                return f"〒{postal_code[:3]}-{postal_code[3:]} "
            case _:
                return ""

    def _municipality_text(self, municipality: Municipality, address_format: AddressFormat) -> str:
        parts: list[str] = []
        if address_format.is_prefecture_included:
            parts.append(
                self._name(
                    municipality.prefecture_name, municipality.prefecture_kana, address_format
                )
            )
        if address_format.is_county_included:
            parts.append(
                self._name(municipality.county_name, municipality.county_kana, address_format)
            )
        parts.extend(
            [
                self._name(municipality.city_name, municipality.city_kana, address_format),
                self._name(municipality.ward_name, municipality.ward_kana, address_format),
            ]
        )
        return "".join(parts)

    def _name(self, name: str, kana: str, address_format: AddressFormat) -> str:
        match address_format.name_script:
            case NameScript.KANJI:
                return name
            case NameScript.KATAKANA:
                if name and not kana:
                    raise ReadingNotFoundError(f"The registry has no reading of {name!r}.")
                return kana

    def _apply_width(self, text: str, address_format: AddressFormat) -> str:
        match address_format.digit_width:
            case DigitWidth.HALF:
                return text.translate(self._HALF_WIDTH_TABLE)
            case DigitWidth.FULL:
                return text.translate(self._FULL_WIDTH_TABLE)

    def _format_numbers(self, town: Town, lot: LotNumber, address_format: AddressFormat) -> str:
        lot_numbers = [self._format_numeral(number, address_format) for number in lot.numbers]
        is_chome_hyphenated = (
            address_format.lot_style is LotStyle.HYPHEN
            and town.chome_number is not None
            and not town.koaza_name
            and bool(lot_numbers)
        )
        if is_chome_hyphenated and town.chome_number is not None:
            return "-".join([self._format_numeral(town.chome_number, address_format), *lot_numbers])
        return (
            self._format_chome(town, address_format)
            + ("" if town.is_street_direction else self._koaza_text(town, address_format))
            + self._format_lot(lot, lot_numbers, address_format)
        )

    def _koaza_text(self, town: Town, address_format: AddressFormat) -> str:
        return self._name(town.koaza_name, town.koaza_kana, address_format)

    def _format_chome(self, town: Town, address_format: AddressFormat) -> str:
        if town.chome_number is None:
            return self._name(town.chome_name, town.chome_kana, address_format)
        is_short = town.chome_name.endswith(self._SHORT_CHOME_MARKER)
        match address_format.name_script, is_short:
            case NameScript.KANJI, True:
                suffix = "丁"
            case NameScript.KANJI, False:
                suffix = "丁目"
            case NameScript.KATAKANA, True:
                suffix = "チョウ"
            case NameScript.KATAKANA, False:
                suffix = "チョウメ"
        return self._format_numeral(town.chome_number, address_format) + suffix

    def _format_lot(
        self, lot: LotNumber, lot_numbers: list[str], address_format: AddressFormat
    ) -> str:
        block_marker, residence_marker, parcel_marker, branch_marker = self._lot_markers(
            address_format.name_script
        )
        match self._resolve_lot_style(lot, address_format.lot_style), lot_numbers:
            case _, []:
                return ""
            case LotStyle.RESIDENCE_INDICATION, [block]:
                return f"{block}{block_marker}"
            case LotStyle.RESIDENCE_INDICATION, [block, residence]:
                return f"{block}{block_marker}{residence}{residence_marker}"
            case LotStyle.RESIDENCE_INDICATION, [block, residence, branch]:
                return f"{block}{block_marker}{residence}-{branch}{residence_marker}"
            case LotStyle.LAND_PARCEL, [block]:
                return f"{block}{parcel_marker}"
            case LotStyle.LAND_PARCEL, [block, residence]:
                return f"{block}{parcel_marker}{residence}"
            case LotStyle.LAND_PARCEL, [block, residence, branch]:
                return f"{block}{parcel_marker}{residence}{branch_marker}{branch}"
            case LotStyle.HYPHEN, _:
                return "-".join(lot_numbers)
            case _:
                raise ValueError(f"Unsupported lot numbers: {lot_numbers}.")

    def _resolve_lot_style(self, lot: LotNumber, lot_style: LotStyle) -> LotStyle:
        match lot_style:
            case LotStyle.AUTOMATIC if lot.system is LotSystem.LAND_PARCEL:
                return LotStyle.LAND_PARCEL
            case LotStyle.AUTOMATIC:
                return LotStyle.RESIDENCE_INDICATION
            case _:
                return lot_style

    def _lot_markers(self, name_script: NameScript) -> tuple[str, str, str, str]:
        match name_script:
            case NameScript.KANJI:
                return "番", "号", "番地", "の"
            case NameScript.KATAKANA:
                return "バン", "ゴウ", "バンチ", "ノ"

    def _format_numeral(self, number: int, address_format: AddressFormat) -> str:
        match address_format.numeral_style:
            case NumeralStyle.ARABIC:
                return str(number)
            case NumeralStyle.KANJI:
                return KanjiNumeralConverter.from_int(number)
