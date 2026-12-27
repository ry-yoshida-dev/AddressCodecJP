# serialization

## Overview

Conversion of `AddressCodec` results and errors to the JSON fields shared by the
command line and the web API, and of results to the tab-separated rows of the command
line.

## Components

| Component | Responsibility |
| --- | --- |
| [result_serializer.py](result_serializer.py) | `ResultSerializer`: fields of matches, decoded addresses, points, nearest addresses, postal code towns, listed areas, and area shapes with optional GeoJSON geometry |
| [result_row_serializer.py](result_row_serializer.py) | `ResultRowSerializer`: tab-separated rows of the same results for the command line |
| [rendered_address.py](rendered_address.py) | `RenderedAddress`: a code with its rendered address, shared by the fields and the rows |
| [error_serializer.py](error_serializer.py) | `ErrorSerializer`: message, type name, and the candidates of an ambiguous address |
| [json_value.py](json_value.py) | `JsonValue`: value types written as JSON |
| [coordinate_parser.py](coordinate_parser.py) | `CoordinateParser`: parses `latitude,longitude` inputs |
| [enum_name_parser.py](enum_name_parser.py) | `EnumNameParser`: converts a text value to an enum member by case-insensitive name |

## Examples

```python
from address_codec_jp import AddressCodec
from address_codec_jp.frontends.serialization import ResultSerializer

with AddressCodec.open() as codec:
    serializer = ResultSerializer(codec)
    print(serializer.location(codec.locate("千代田区丸の内1-9-1")))
```
