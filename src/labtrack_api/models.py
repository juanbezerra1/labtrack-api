"""What goes in and what comes out.

The request models repeat the CHECK constraints of labtrack-db (a code looks like P0042, a session lasts at
most six hours...) so that a mistake is reported with its place in the request ("body.trials.3.onset_s")
before any SQL runs. The database stays the authority: whatever these models let through, the constraints
still judge, and tests send data that passes the models and fails the database on purpose.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Modality = Literal["emg", "eeg", "force"]
SessionStatus = Literal["scheduled", "completed", "cancelled", "no_show"]
QcStatus = Literal["pending", "passed", "flagged", "rejected"]
DeviceKind = Literal["emg_amplifier", "eeg_amplifier", "dynamometer", "stimulator"]
CalibrationStatus = Literal["retired", "never_calibrated", "overdue", "due_soon", "ok"]
Progress = Literal["not_started", "in_progress", "finished", "withdrawn"]
ResearcherRole = Literal["pi", "postdoc", "phd", "msc", "technician"]
Group = Literal["control", "intervention"]

STUDY_CODE = r"^[A-Z]{2,6}-[0-9]{2}$"
PARTICIPANT_CODE = r"^P[0-9]{4,6}$"
ROOM = r"^R[0-9]{2}$"
MAX_FEATURES_PER_REQUEST = 20_000


def _no_nul(value: str) -> str:
    # PostgreSQL text cannot hold a NUL byte; saying so here gives the error a place in the request.
    if "\x00" in value:
        raise ValueError("must not contain the NUL character (0x00)")
    return value


Text = Annotated[str, AfterValidator(_no_nul)]


class Strict(BaseModel):
    """Requests refuse fields they do not know: a misspelled optional field would otherwise be ignored silently."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------- responses


class Health(BaseModel):
    status: Literal["ok"]
    api_version: str
    database: str


class StudyOut(BaseModel):
    code: str
    title: str
    started_on: date
    ended_on: date | None
    planned_visits: int
    target_n: int
    enrolled: int
    finished: int
    in_progress: int
    not_started: int
    withdrawn: int


class ParticipantOut(BaseModel):
    code: str
    birth_year: int
    sex: Literal["F", "M"]
    dominant_hand: Literal["right", "left", "ambidextrous"]
    consent_signed_on: date
    withdrawn_on: date | None


class ResearcherOut(BaseModel):
    """Who can run a session. The e-mail address is in the database and not here: nobody needs it to book a visit."""

    researcher_id: int
    full_name: str
    role: ResearcherRole
    hired_on: date
    left_on: date | None = Field(description="The first day the person is no longer employed; null while they are.")


class ProgressOut(BaseModel):
    """One enrollment: how far a participant is in a study (from the view lab.v_participant_progress)."""

    study_code: str
    participant_code: str
    group_label: Group
    enrolled_on: date
    planned_visits: int
    completed_visits: int
    scheduled_visits: int
    missed_visits: int
    last_completed_at: AwareDatetime | None
    progress: Progress


class ParticipantDetail(ParticipantOut):
    enrollments: list[ProgressOut]


class SessionRow(BaseModel):
    """A session as the view lab.v_session_detail shows it."""

    session_id: int
    study_code: str
    participant_code: str
    group_label: Group
    visit_no: int
    researcher: str
    room: str
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    duration_min: int
    status: SessionStatus


class DeviceRef(BaseModel):
    device_id: int
    kind: DeviceKind
    model: str
    serial_no: str


class RecordingRow(BaseModel):
    recording_id: int
    device_id: int
    modality: Modality
    block_no: int
    recorded_at: AwareDatetime
    duration_s: float
    qc: QcStatus
    n_trials: int
    n_valid_trials: int
    valid_pct: float | None


class SessionDetail(SessionRow):
    researcher_id: int
    protocol_version: str
    notes: dict[str, Any]
    created_at: AwareDatetime
    updated_at: AwareDatetime
    devices: list[DeviceRef]
    recordings: list[RecordingRow]


class ChannelOut(BaseModel):
    channel_no: int
    label: str
    unit: str


class RecordingDetail(BaseModel):
    recording_id: int
    session_id: int
    device_id: int
    device_serial: str
    modality: Modality
    block_no: int
    sampling_rate_hz: int
    n_channels: int
    recorded_at: AwareDatetime
    duration_s: float
    size_bytes: int
    sha256: str
    storage_uri: str
    qc: QcStatus
    n_trials: int
    n_valid_trials: int
    valid_pct: float | None
    device_calibrated: bool = Field(
        description="Whether a passed calibration covered the device on the recording's day."
    )
    channels: list[ChannelOut]


class FeatureValue(BaseModel):
    channel_no: int
    feature: str
    unit: str
    value: float


class TrialOut(BaseModel):
    trial_id: int
    trial_no: int
    condition: str
    onset_s: float
    duration_s: float
    valid: bool
    reject_reason: str | None
    features: list[FeatureValue] | None = Field(
        default=None, description="Present only when the request asked for include_features=true."
    )


class TrialsCreated(BaseModel):
    recording_id: int
    trials_created: int
    features_created: int


class DeviceStatus(BaseModel):
    """A device and where its calibration stands (from the view lab.v_device_status)."""

    device_id: int
    kind: DeviceKind
    model: str
    serial_no: str
    home_room: str
    last_passed_on: date | None
    valid_until: date | None
    calibration_status: CalibrationStatus
    days_overdue: int


class DeviceList(BaseModel):
    as_of: date = Field(description="The day 'overdue' and 'due soon' were judged against.")
    items: list[DeviceStatus]


class CalibrationOut(BaseModel):
    calibration_id: int
    performed_on: date
    valid_until: date
    passed: bool
    performed_by: str
    notes: str | None


class DeviceDetail(DeviceStatus):
    as_of: date
    calibrations: list[CalibrationOut]


class ThroughputRow(BaseModel):
    month: date
    study_code: str
    sessions_completed: int
    sessions_missed: int
    recordings: int
    hours_recorded: float


class UncalibratedRow(BaseModel):
    device_id: int
    serial_no: str
    kind: DeviceKind
    recordings: int
    first_day: date
    last_day: date


# ---------------------------------------------------------------- requests


class ParticipantIn(Strict):
    code: str = Field(pattern=PARTICIPANT_CODE, examples=["P0042"], description="A pseudonym: P and 4 to 6 digits.")
    birth_year: int = Field(ge=1930, le=2010)
    sex: Literal["F", "M"]
    dominant_hand: Literal["right", "left", "ambidextrous"]
    consent_signed_on: date


class EnrollmentIn(Strict):
    participant_code: str = Field(pattern=PARTICIPANT_CODE, examples=["P0042"])
    group_label: Group
    enrolled_on: date


class SessionIn(Strict):
    study_code: str = Field(pattern=STUDY_CODE, examples=["FFB-01"])
    participant_code: str = Field(pattern=PARTICIPANT_CODE, examples=["P0042"])
    researcher_id: int = Field(ge=1)
    visit_no: int = Field(ge=1, le=20)
    room: str = Field(pattern=ROOM, examples=["R03"])
    starts_at: AwareDatetime = Field(description="With a UTC offset: 2026-11-30T09:00:00-03:00")
    ends_at: AwareDatetime
    protocol_version: str = Field(default="v2", pattern=r"^v[0-9]+$")
    device_ids: list[int] = Field(min_length=1, max_length=10, description="The devices booked for the session.")
    notes: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _times_and_devices(self) -> SessionIn:
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        if (self.ends_at - self.starts_at).total_seconds() > 6 * 3600:
            raise ValueError("a session lasts at most 6 hours")
        if len(set(self.device_ids)) != len(self.device_ids):
            raise ValueError("device_ids lists a device twice")
        if any(d < 1 for d in self.device_ids):
            raise ValueError("device_ids must be positive")
        if len(json.dumps(self.notes, default=str)) > 4000:
            raise ValueError("notes is larger than 4000 characters")
        return self


class SessionPatch(Strict):
    status: Literal["cancelled", "no_show"] = Field(
        description="Only a scheduled session can be cancelled or marked no-show. To complete one, POST .../complete."
    )


class ChannelIn(Strict):
    label: Text = Field(min_length=1, max_length=40, examples=["biceps_L"])
    unit: Literal["uV", "mV", "V", "N"]


class RecordingIn(Strict):
    device_id: int = Field(ge=1)
    modality: Modality
    block_no: int = Field(default=1, ge=1, le=32767)
    sampling_rate_hz: int = Field(ge=1, le=100000)
    recorded_at: AwareDatetime
    duration_s: float = Field(gt=0, le=999999.99, allow_inf_nan=False)
    size_bytes: int = Field(ge=0, le=2**63 - 1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$", description="Lowercase hex of the file's SHA-256.")
    storage_uri: str = Field(pattern=r"^(s3|file)://\S+$", max_length=1000, examples=["s3://lab-data/P0042/v1_emg.edf"])
    channels: list[ChannelIn] = Field(
        min_length=1, max_length=256, description="One entry per channel, in order: channel 1 first."
    )


class CompleteIn(Strict):
    recordings: list[RecordingIn] = Field(
        min_length=1, max_length=20, description="A completed session has at least one recording."
    )


class QcPatch(Strict):
    qc: Literal["passed", "flagged", "rejected"]


class FeatureIn(Strict):
    channel_no: int = Field(ge=1, le=256)
    feature: str = Field(min_length=1, max_length=40, examples=["rms"], description="A name from lab.feature_def.")
    value: float = Field(allow_inf_nan=False)


class TrialIn(Strict):
    trial_no: int = Field(ge=1, le=2**31 - 1)
    condition: Text = Field(min_length=1, max_length=60, examples=["hold_20_fb"])
    onset_s: float = Field(ge=0, le=99999.999, allow_inf_nan=False)
    duration_s: float = Field(gt=0, le=999.999, allow_inf_nan=False)
    valid: bool = True
    reject_reason: Text | None = Field(default=None, min_length=1, max_length=200)
    features: list[FeatureIn] = Field(default_factory=list, max_length=5000)

    @model_validator(mode="after")
    def _reason_and_features(self) -> TrialIn:
        if self.valid and self.reject_reason is not None:
            raise ValueError("a valid trial has no reject_reason")
        if not self.valid and self.reject_reason is None:
            raise ValueError("a rejected trial (valid: false) needs a reject_reason")
        seen = {(f.channel_no, f.feature) for f in self.features}
        if len(seen) != len(self.features):
            raise ValueError("the same feature appears twice for one channel")
        return self


class TrialsIn(Strict):
    trials: list[TrialIn] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def _sizes(self) -> TrialsIn:
        numbers = [t.trial_no for t in self.trials]
        if len(set(numbers)) != len(numbers):
            raise ValueError("trial_no appears twice in the request")
        if sum(len(t.features) for t in self.trials) > MAX_FEATURES_PER_REQUEST:
            raise ValueError(f"at most {MAX_FEATURES_PER_REQUEST} feature values per request")
        return self
