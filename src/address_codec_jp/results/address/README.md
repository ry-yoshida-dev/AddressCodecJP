# address

## Overview

Results of looking up one address: how its text matched, its representative point, and
its shape.

## Components

| Component | Responsibility |
| --- | --- |
| [match.py](match.py) | `AddressMatch`: matched `Address`, remainder, postal code, and loosest name comparison of an input |
| [location.py](location.py) | `AddressLocation`: representative point of an address, the area it stands for, and the enclosing area containing it |
| [boundary_check.py](boundary_check.py) | `BoundaryCheck`: whether a point was checked against the census town boundaries and lies inside its municipality |
| [area.py](area.py) | `AddressArea`: shape of an address and the area it stands for, with its sources |
