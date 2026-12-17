from typing import Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class ConnectionSchema(BaseModel):
    waba_id: str = Field(..., min_length=5, max_length=64)
    phone_number_id: str = Field(..., min_length=5, max_length=64)
    # Blank on edit = keep the saved value
    access_token: Optional[str] = Field(None, max_length=1000)
    app_secret: Optional[str] = Field(None, max_length=255)

    @field_validator("waba_id", "phone_number_id", "access_token", "app_secret", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() or None if isinstance(v, str) else v


class SignupSchema(BaseModel):
    """What Meta's signup window hands the browser. The IDs are only hints: the code's token must confirm them."""

    code: Optional[str] = Field(None, min_length=10, max_length=2000)
    # where Meta sent the code; Meta wants the same address back with it
    redirect_uri: Optional[str] = Field(None, pattern=r"^https://\S+$", max_length=500)
    ticket: Optional[str] = Field(None, max_length=8000)  # instead of a code: choosing one of several numbers
    waba_id: Optional[str] = Field(None, pattern=r"^\d{5,64}$")
    phone_number_id: Optional[str] = Field(None, pattern=r"^\d{5,64}$")
    business_id: Optional[str] = Field(None, pattern=r"^\d{5,64}$")
    keep_app: bool = False  # the number stays in the WhatsApp Business phone app

    @model_validator(mode="after")
    def _code_or_ticket(self):
        if not self.ticket and not (self.code and self.redirect_uri):
            raise ValueError("Meta's sign-in is missing. Please try again.")
        return self


class PinSchema(BaseModel):
    pin: str = Field(..., pattern=r"^\d{6}$")


class TestMessageSchema(BaseModel):
    to: str = Field(..., min_length=8, max_length=20)
    text: str = Field("Hello from our WhatsApp workspace!", min_length=1, max_length=1000)

    @field_validator("to")
    @classmethod
    def _digits(cls, v: str) -> str:
        digits = "".join(ch for ch in v if ch.isdigit())
        if len(digits) < 8:
            raise ValueError("Enter the number with its country code, e.g. 919876543210")
        return digits
