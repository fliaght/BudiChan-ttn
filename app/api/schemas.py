"""Response shapes of the downstream API. These models are also the data contract shown in /docs (OpenAPI).

Compatibility rule: inside v1 we only ADD fields. We never remove, rename or change the type of a field.
Breaking changes go to /api/v2.
"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")



class ErrorBody(BaseModel):
    code: str = Field(examples=["unauthorized"])
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class Meta(BaseModel):
    generated_at: str = Field(description="When the server made this response (UTC)", examples=["2026-11-28T13:05:00Z"])
    count: int = Field(description="Number of items in data")


class ItemResponse(BaseModel, Generic[T]):
    data: T
    meta: Meta


# ---------------------------------------------------------------- business objects

class Coordinates(BaseModel):
    latitude: float = Field(description="Degrees north, -90 to 90", examples=[49.444])
    longitude: float = Field(description="Degrees east, -180 to 180", examples=[7.7687])


class Location(BaseModel):
    name: str | None = Field(description="Place name; null if not known", examples=["Stiftsplatz, Kaiserslautern"])
    coordinates: Coordinates | None = Field(description="Position in EPSG:4326 (WGS 84, decimal degrees); "
                                                        "null if not known")
    crs: str = Field(description="Coordinate reference system of coordinates. Always EPSG:4326",
                     examples=["EPSG:4326"])


class DeviceReport(BaseModel):
    id: str = Field(description="Device ID (the LoRa device number)", examples=["1"])
    location: Location
    sensors: dict[str, int | float | str | None] = Field(
        description="All sensor readings of the slot: {sensor name: value}. Normally one message per device; if "
                    "there are more, they are merged: counts summed, temperature / PM averaged, max_speed = highest. "
                    "Sensors with no value are left out.",
        examples=[{"bicycles": 1, "cars": 4, "max_speed": 9.4, "pedestrians": 31, "pm10": 13.9, "pm2_5": 8.4,
                   "temperature": 5.7, "vehicles": 5}])


class SensorStats(BaseModel):
    average: float = Field(description="Mean of all values of the day", examples=[21.4])
    median: int | float = Field(description="Middle value of the day", examples=[18])
    std_dev: float = Field(description="Standard deviation (population) of all values of the day", examples=[17.9])


class DeviceSummary(BaseModel):
    id: str = Field(examples=["1"])
    location: Location
    sensors: dict[str, SensorStats] = Field(description="{sensor name: statistics of the day}")


class IngestResult(BaseModel):
    ok: bool
    unchanged: bool
    readings_new: int
    devices: int
    error: str | None
    warnings: list[str]
