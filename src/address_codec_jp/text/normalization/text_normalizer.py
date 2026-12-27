import re
import unicodedata
from typing import ClassVar

from address_codec_jp.text.normalization.kanji_numeral_converter import KanjiNumeralConverter
from address_codec_jp.text.normalization.kanji_variants import KanjiVariants


class TextNormalizer:
    """
    Canonical text forms used to compare addresses with registry names.

    ``normalize`` produces the strict form: invisible characters such as variation
    selectors and quotes are removed, width, whitespace, postal code, dash, and
    kanji numeral variants are unified, and a dash after katakana becomes the long vowel
    ``ー`` (``流通センタ－`` equals ``流通センター``) unless a digit follows it, where it
    separates the name from a number (``ニセコ-123``). A kanji numeral run that is valid only
    without its leading ``一`` keeps that ``一`` as part of the preceding name
    (``九ノ一十二番`` becomes ``9ノ一12番``). A kanji numeral before the connective ``の``,
    ``ノ``, or ``之`` is converted whichever of them is written (``一之江`` becomes
    ``1之江``). Whitespace between two digits becomes a dash, so separate numbers are not
    joined (``本市１ 12番`` becomes ``本市1-12番``). Whitespace between the end of a lot
    number (a numeral, ``番``, ``番地``, or ``号``) and a kanji numeral becomes
    ``REMAINDER_BOUNDARY``, since the numeral starts a building name or room rather than
    another lot number (``5 一番館`` becomes ``5 1番館``). Characters that the registry
    uses to tell towns apart are kept. Sapporo-style abbreviations such as ``北3西1`` are
    expanded to ``北3条西1丁目``. ``fold`` additionally unifies ``ヶ``/``ケ``/``が``/``ガ``,
    ``の``/``ノ``/``之`` and old-style kanji for a loose comparison. Folding keeps the
    text length, so positions in the strict and folded forms correspond.
    """

    KANJI_CHARACTERS: ClassVar[str] = "㐀-鿿豈-﫿々"
    REMAINDER_BOUNDARY: ClassVar[str] = " "
    _NUMERALS: ClassVar[str] = "0-9" + KanjiNumeralConverter.CHARACTERS
    _POSTAL_CODE: ClassVar[re.Pattern[str]] = re.compile(
        r"^〒?(?P<head>[0-9]{3})-?(?P<tail>[0-9]{4})"
    )
    # Zero-width characters, the soft hyphen, and variation selectors (including IVS)
    # carry no address content but stop names from matching.
    _INVISIBLE: ClassVar[re.Pattern[str]] = re.compile("[­​-‏⁠﻿︀-️\U000e0100-\U000e01ef]")
    _QUOTES: ClassVar[re.Pattern[str]] = re.compile("[\"'`“”‘’]")
    _WHITESPACE: ClassVar[re.Pattern[str]] = re.compile(r"\s+")
    _WHITESPACE_BETWEEN_NUMBERS: ClassVar[re.Pattern[str]] = re.compile(r"(?<=[0-9])\s+(?=[0-9])")
    # Lot numbers end with a digit or a marker such as 番, 番地, or 号.
    _WHITESPACE_BEFORE_KANJI_NUMBER: ClassVar[re.Pattern[str]] = re.compile(
        f"(?:(?<=[{_NUMERALS}番号])|(?<=番地))\\s+(?=[{KanjiNumeralConverter.CHARACTERS}])"
    )
    # Every whitespace except the single space that _WHITESPACE_BEFORE_KANJI_NUMBER leaves.
    _WHITESPACE_OUTSIDE_BOUNDARY: ClassVar[re.Pattern[str]] = re.compile(
        f"(?<![{_NUMERALS}番号])(?<!番地)\\s+|\\s+(?![{KanjiNumeralConverter.CHARACTERS}])"
    )
    _KE_VARIANTS: ClassVar[re.Pattern[str]] = re.compile(
        f"(?<=[{KANJI_CHARACTERS}0-9])[ヶヵケがガ](?=[{KANJI_CHARACTERS}0-9])"
    )
    _NO_VARIANTS: ClassVar[re.Pattern[str]] = re.compile(
        f"(?<=[{KANJI_CHARACTERS}0-9])[のノ之](?=[{KANJI_CHARACTERS}0-9])"
    )
    _DASH_VARIANTS: ClassVar[re.Pattern[str]] = re.compile("[‐‑‒–—―−﹣－⁃─━➖]")
    _LONG_VOWEL_DASH: ClassVar[re.Pattern[str]] = re.compile(
        f"(?<=[{_NUMERALS}])[ーｰ](?=[{_NUMERALS}])"
    )
    _KANJI_ONE_DASH: ClassVar[re.Pattern[str]] = re.compile("(?<=[0-9])一(?=[0-9])")
    # A single katakana before a dash is an iroha koaza or lot prefix (ノ-14), not a word.
    _KATAKANA_LONG_VOWEL: ClassVar[re.Pattern[str]] = re.compile("(?<=[ァ-ヴ]{2})-(?![0-9])")
    _TRAILING_LONG_VOWEL: ClassVar[re.Pattern[str]] = re.compile("(?<=[ァ-ヴ]{2})ー$")
    _KANJI_NUMBER: ClassVar[re.Pattern[str]] = re.compile(
        f"[{KanjiNumeralConverter.CHARACTERS}]+(?=丁目|丁|番|号|条|線|地割|の|ノ|之|-)"
    )
    _TRAILING_KANJI_NUMBER: ClassVar[re.Pattern[str]] = re.compile(
        f"[{KanjiNumeralConverter.CHARACTERS}]+$"
    )
    _NAME_ENDING_NUMERAL: ClassVar[str] = "一"
    # Sapporo-style grid addresses abbreviate 北3条西1丁目 as 北3西1.
    _GRID_ABBREVIATION: ClassVar[re.Pattern[str]] = re.compile(
        f"(?<![{_NUMERALS}])(?P<row>[北南][{_NUMERALS}]+)(?P<column>[東西][{_NUMERALS}]+)"
        + f"(?![{_NUMERALS}条丁])"
    )
    _REPEATED_DASH: ClassVar[re.Pattern[str]] = re.compile("-{2,}")
    _SUFFIX_SEARCH_SLACK: ClassVar[int] = 8

    def normalize(self, text: str) -> str:
        """
        Normalize address text into the strict form.

        Parameters
        ----------
        text : str
            Raw address or registry name.

        Returns
        -------
        str
            Normalized text.
        """
        return self._normalize(text, is_trailing_number_converted=True)

    def extract_postal_code(self, text: str) -> str | None:
        """
        Read the postal code that ``normalize`` removes from the start of an address.

        Parameters
        ----------
        text : str
            Raw address, e.g. ``〒100-0005 東京都千代田区丸の内``.

        Returns
        -------
        str | None
            Seven-digit postal code, or ``None`` when the address does not start with one.
        """
        prepared = self._prepare(text)
        prepared = self._WHITESPACE_BETWEEN_NUMBERS.sub("-", prepared)
        prepared = self._normalize_dashes(self._WHITESPACE.sub("", prepared))
        matched = self._POSTAL_CODE.match(prepared)
        if matched is None:
            return None
        return matched.group("head") + matched.group("tail")

    def parse_postal_code(self, text: str) -> str:
        """
        Read a postal code written on its own.

        Parameters
        ----------
        text : str
            Postal code such as ``100-0005``, ``〒1000005``, or ``１００－０００５``.

        Returns
        -------
        str
            Seven-digit postal code.

        Raises
        ------
        ValueError
            If the text is not a postal code.
        """
        prepared = self._normalize_dashes(self._WHITESPACE.sub("", self._prepare(text)))
        matched = self._POSTAL_CODE.fullmatch(prepared)
        if matched is None:
            raise ValueError(f"Invalid postal code: {text!r}.")
        return matched.group("head") + matched.group("tail")

    def describe_empty(self, text: str) -> str:
        """
        Explain why a text normalizes to nothing.

        Parameters
        ----------
        text : str
            Raw text whose ``normalize`` result is empty.

        Returns
        -------
        str
            Message that tells a postal code written alone from a blank text.
        """
        if self.extract_postal_code(text) is not None:
            return f"Address {text!r} has only a postal code; list its towns by postal code."
        return "Address must not be blank."

    def normalize_name(self, name: str) -> set[str]:
        """
        Normalize a registry name into every strict form it can take inside an address.

        A trailing kanji numeral, as in ``九ノ一``, is converted when the name ends the
        address but kept when lot numbers follow it, so both forms are returned. A name
        that ends in a long vowel after katakana, as in ``流通センタ－``, is also returned
        with a dash, as it reads when a number follows (``流通センタ-1丁目``).

        Parameters
        ----------
        name : str
            Registry name such as an oaza or koaza name.

        Returns
        -------
        set[str]
            Every normalized form.
        """
        forms = {
            self._normalize(name, is_trailing_number_converted=True),
            self._normalize(name, is_trailing_number_converted=False),
        }
        return forms | {self._TRAILING_LONG_VOWEL.sub("-", form) for form in forms}

    def find_original_suffix(self, text: str, normalized_suffix: str) -> str:
        """
        Find the end of a raw text that a suffix of its normalized form came from.

        Parameters
        ----------
        text : str
            Raw text as given to ``normalize``.
        normalized_suffix : str
            Suffix of ``normalize(text)``, such as the text left after a match.

        Returns
        -------
        str
            Shortest end of ``text`` that normalizes to ``normalized_suffix``, without
            surrounding whitespace, or ``normalized_suffix`` itself when no end of
            ``text`` normalizes to it. Ends whose normalized form is clearly shorter or
            longer than ``normalized_suffix`` are not searched.
        """
        if not normalized_suffix:
            return ""
        last_start = self._find_last_start(text, len(normalized_suffix) - self._SUFFIX_SEARCH_SLACK)
        for start in range(last_start, -1, -1):
            candidate = text[start:]
            normalized_candidate = self.normalize(candidate)
            if normalized_candidate == normalized_suffix:
                return candidate.strip()
            if len(normalized_candidate) > len(normalized_suffix) + self._SUFFIX_SEARCH_SLACK:
                break
        return normalized_suffix

    def _find_last_start(self, text: str, minimum_length: int) -> int:
        """
        Find the last start of an end of ``text`` whose normalized form is long enough.

        A longer end of a text normalizes to a text at least as long, so the start is found
        by bisection instead of normalizing every end; ``-1`` means that no end is long
        enough.
        """
        low, high = -1, len(text) - 1
        while low < high:
            middle = (low + high + 1) // 2
            if len(self.normalize(text[middle:])) >= minimum_length:
                low = middle
            else:
                high = middle - 1
        return low

    def _prepare(self, text: str) -> str:
        normalized = unicodedata.normalize("NFKC", self._INVISIBLE.sub("", text))
        return self._QUOTES.sub("", normalized)

    def _normalize(self, text: str, *, is_trailing_number_converted: bool) -> str:
        normalized = self._prepare(text)
        normalized = self._WHITESPACE_BETWEEN_NUMBERS.sub("-", normalized)
        normalized = self._WHITESPACE_BEFORE_KANJI_NUMBER.sub(self.REMAINDER_BOUNDARY, normalized)
        normalized = self._WHITESPACE_OUTSIDE_BOUNDARY.sub("", normalized)
        normalized = self._normalize_dashes(normalized)
        normalized = self._POSTAL_CODE.sub("", normalized).lstrip(self.REMAINDER_BOUNDARY)
        normalized = self._GRID_ABBREVIATION.sub(r"\g<row>条\g<column>丁目", normalized)
        normalized = self._convert_kanji_numbers(
            normalized, is_trailing_number_converted=is_trailing_number_converted
        )
        normalized = self._normalize_dashes(normalized)
        return self._REPEATED_DASH.sub("-", normalized).strip("-" + self.REMAINDER_BOUNDARY)

    def fold(self, normalized_text: str) -> str:
        """
        Fold notation variants of strictly normalized text for a loose comparison.

        Parameters
        ----------
        normalized_text : str
            Text returned by ``normalize``.

        Returns
        -------
        str
            Folded text of the same length.
        """
        folded = normalized_text.translate(KanjiVariants.TABLE)
        folded = self._KE_VARIANTS.sub("ケ", folded)
        return self._NO_VARIANTS.sub("の", folded)

    def _convert_kanji_numbers(self, text: str, *, is_trailing_number_converted: bool) -> str:
        patterns = [self._KANJI_NUMBER]
        if is_trailing_number_converted:
            patterns.append(self._TRAILING_KANJI_NUMBER)
        for pattern in patterns:
            text = pattern.sub(self._replace_kanji_number, text)
        return text

    def _replace_kanji_number(self, matched: re.Match[str]) -> str:
        text = matched.group()
        value = KanjiNumeralConverter.parse(text)
        if value is not None:
            return str(value)
        name_ending = text[:1]
        number_value = KanjiNumeralConverter.parse(text[1:])
        if name_ending == self._NAME_ENDING_NUMERAL and number_value is not None:
            return name_ending + str(number_value)
        return text

    def _normalize_dashes(self, text: str) -> str:
        text = self._DASH_VARIANTS.sub("-", text)
        text = self._KATAKANA_LONG_VOWEL.sub("ー", text)
        text = self._LONG_VOWEL_DASH.sub("-", text)
        return self._KANJI_ONE_DASH.sub("-", text)
