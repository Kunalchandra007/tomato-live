from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

Latitude = Annotated[float, Field(ge=-90, le=90)]
Longitude = Annotated[float, Field(ge=-180, le=180)]


class Point(BaseModel):
    lat: Latitude
    lng: Longitude


class Login(BaseModel):
    email: str = Field(min_length=3, max_length=320, examples=["alice@example.org"])
    password: str = Field(min_length=1, max_length=256, examples=["example-passphrase"])

    @field_validator("email")
    @classmethod
    def normalize(cls, value):
        if "@" not in value:
            raise ValueError("Invalid email")
        return value.strip().lower()


class Registration(Login):
    role: Literal["customer", "restaurant", "rider"] = "customer"
    lat: Latitude | None = None
    lng: Longitude | None = None
    capacity: int = Field(2, ge=1, le=100)


class Actors(BaseModel):
    riders: int = Field(0, ge=0, le=10000)
    restaurants: int = Field(0, ge=0, le=10000)
    customers: int = Field(0, ge=0, le=10000)
    near: Point
    rider_capacity: int = Field(2, ge=1, le=100)
