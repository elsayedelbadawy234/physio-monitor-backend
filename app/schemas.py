"""Request models. Response shapes are plain dicts built next to the SQL that reads them."""
import re
from datetime import datetime
from typing import Literal, Optional

from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

# Deliberately not EmailStr: this deployment uses internal domains such as
# physio.local, which strict deliverability checks reject. Format only.
Email = Annotated[str, StringConstraints(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)]

Role = Literal["admin", "physio", "patient"]
TemperatureSource = Literal["external_thermometer", "device_sensor_die"]


class LoginIn(BaseModel):
    email: Email
    password: str = Field(min_length=1)


class RegisterIn(BaseModel):
    """A clinician creating their own account from the register page."""

    full_name: str = Field(min_length=2, max_length=120)
    email: Email
    password: str = Field(min_length=8)

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str) -> str:
        if not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
            raise ValueError("Include at least one letter and one number.")
        return value


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=8)


class UserCreateIn(BaseModel):
    email: Email
    password: str = Field(min_length=8)
    full_name: str = Field(min_length=2, max_length=200)
    role: Role


class UserUpdateIn(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=200)
    role: Optional[Role] = None
    is_active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=8)

    @model_validator(mode="after")
    def at_least_one(self):
        if not self.model_fields_set:
            raise ValueError("Nothing to update")
        return self


class PatientCreateIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=200)
    date_of_birth: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    sex: Optional[Literal["male", "female", "other"]] = None
    height_cm: Optional[float] = Field(default=None, gt=0, le=300)
    weight_kg: Optional[float] = Field(default=None, gt=0, le=500)
    primary_condition: Optional[str] = Field(default=None, max_length=200)
    notes: Optional[str] = Field(default=None, max_length=4000)
    user_id: Optional[str] = None


class PatientUpdateIn(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=200)
    date_of_birth: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    sex: Optional[Literal["male", "female", "other"]] = None
    height_cm: Optional[float] = Field(default=None, gt=0, le=300)
    weight_kg: Optional[float] = Field(default=None, gt=0, le=500)
    primary_condition: Optional[str] = Field(default=None, max_length=200)
    notes: Optional[str] = Field(default=None, max_length=4000)
    user_id: Optional[str] = None

    @model_validator(mode="after")
    def at_least_one(self):
        if not self.model_fields_set:
            raise ValueError("Nothing to update")
        return self


class ManualReadingIn(BaseModel):
    """A reading a clinician enters from a cuff and/or a thermometer."""

    recorded_at: Optional[datetime] = None
    heart_rate: Optional[float] = Field(default=None, gt=0, lt=300)
    spo2: Optional[float] = Field(default=None, ge=50, le=100)
    systolic_bp: Optional[int] = Field(default=None, ge=50, le=300)
    diastolic_bp: Optional[int] = Field(default=None, ge=20, le=200)
    temperature_c: Optional[float] = Field(default=None, ge=30, le=45)
    temperature_source: Optional[TemperatureSource] = None
    sensor_accuracy_pct: Optional[float] = Field(default=None, ge=0, le=100)
    fall_detected: Optional[bool] = None
    notes: Optional[str] = Field(default=None, max_length=2000)
    is_synthetic: bool = False

    @model_validator(mode="after")
    def check_measurements(self):
        if not any(
            v is not None
            for v in (self.heart_rate, self.spo2, self.systolic_bp, self.temperature_c)
        ):
            raise ValueError("Provide at least one measured value")
        if (self.systolic_bp is None) != (self.diastolic_bp is None):
            raise ValueError("systolic_bp and diastolic_bp must be sent together")
        if self.temperature_c is not None and self.temperature_source is None:
            raise ValueError(
                "temperature_c needs temperature_source so the reading is not mistaken for a body temperature"
            )
        return self


class DeviceReadingIn(BaseModel):
    """What the ESP32 posts. Heart rate and SpO2 are the only values it can measure."""

    device_id: str = Field(min_length=1, max_length=100)
    client_ref: Optional[str] = Field(default=None, max_length=100)
    recorded_at: Optional[datetime] = None
    heart_rate: Optional[float] = Field(default=None, gt=0, lt=300)
    spo2: Optional[float] = Field(default=None, ge=50, le=100)
    temperature_c: Optional[float] = Field(default=None, ge=30, le=45)
    temperature_source: Optional[TemperatureSource] = None
    sensor_accuracy_pct: Optional[float] = Field(default=None, ge=0, le=100)
    fall_detected: Optional[bool] = None
    finger_detected: Optional[bool] = None
    firmware_version: Optional[str] = Field(default=None, max_length=50)

    @model_validator(mode="after")
    def check_measurements(self):
        if self.heart_rate is None and self.spo2 is None:
            raise ValueError(
                "heart_rate or spo2 is required: 0,0 is the firmware's no-finger state, not a reading"
            )
        if self.temperature_c is not None and self.temperature_source != "external_thermometer":
            raise ValueError(
                'This hardware has no temperature sensor: the old firmware printed a hardcoded 36.8. '
                'Send temperature_c only with temperature_source="external_thermometer".'
            )
        return self


class SessionCreateIn(BaseModel):
    patient_id: str
    exercise: Optional[str] = Field(default=None, max_length=200)
    started_at: Optional[datetime] = None
    notes: Optional[str] = Field(default=None, max_length=4000)


class SessionUpdateIn(BaseModel):
    ended_at: Optional[datetime] = None
    exercise: Optional[str] = Field(default=None, max_length=200)
    reps: Optional[int] = Field(default=None, ge=0, le=10000)
    pain_score: Optional[float] = Field(default=None, ge=0, le=10)
    notes: Optional[str] = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def at_least_one(self):
        if not self.model_fields_set:
            raise ValueError("Nothing to update")
        return self


class ReportCreateIn(BaseModel):
    patient_id: str
    session_id: Optional[str] = None
    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    notes: Optional[str] = Field(default=None, max_length=4000)
    # Off by default: the report lists measured values and threshold flags only.
    include_model_output: bool = False


class ReadingCompletionIn(BaseModel):
    """Blood pressure and temperature a clinician adds to a device reading."""

    systolic_bp: int = Field(ge=50, le=300)
    diastolic_bp: int = Field(ge=20, le=200)
    temperature_c: Optional[float] = Field(default=None, ge=30, le=45)
    temperature_source: Optional[TemperatureSource] = None
    notes: Optional[str] = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def check_temperature(self):
        if self.temperature_c is not None and self.temperature_source is None:
            raise ValueError(
                "temperature_c needs temperature_source so the value is not mistaken for a device measurement"
            )
        return self


class AgentRunIn(BaseModel):
    session_id: Optional[str] = None
