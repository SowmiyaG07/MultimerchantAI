from pydantic import AliasChoices, BaseModel, Field,field_validator,model_validator
from datetime import date



class chatrequest(BaseModel):
    # The JWT is the only source of identity. customer_id is optional:
    # when the app sends it, it must equal the JWT's customer (chat.py
    # returns 403 otherwise); when it is missing, the JWT's customer is used.
    # session_id: send the one from the previous response to continue a
    # conversation; leave it out to start a new one (server creates it).
    # Each field also accepts the camelCase / PascalCase spelling the
    # mobile app may send (same names the deployed GiftcardAgent accepts).
    customer_id : int | None = Field(
        None, gt=0,
        validation_alias=AliasChoices("customer_id", "customerId", "CustomerId"),
    )
    session_id : str | None = Field(
        None, min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$",
        validation_alias=AliasChoices("session_id", "sessionId", "SessionId"),
    )
    message : str = Field(...,min_length=2,max_length=2000)
    latitude : float | None = Field (None,ge=-90,le=90)
    longitude : float | None = Field(None,ge=-180 , le = 180)

    from_date : date | None = Field(
        None, validation_alias=AliasChoices("from_date", "fromDate", "FromDate"),
    )
    to_date : date | None = Field(
        None, validation_alias=AliasChoices("to_date", "toDate", "ToDate"),
    )

    @field_validator("customer_id", "session_id", mode="before")
    @classmethod
    def blank_to_none(cls, value):
        # The app may send "" or null when it has no value: same as not sent.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("from_date","to_date",mode="before")
    @classmethod
    def validatedate(cls,value):
        if value is None:
            return None
        if isinstance(value,str):
            if not value.strip():
                return None
        return value
    
    @model_validator(mode="after")
    def _validatedaterange(self):
        if self.from_date and self.to_date and self.from_date > self.to_date :
            raise ValueError("From_date cannot be greater than to date")
        return self
    
         
    
class chatresponse(BaseModel):
    answer : str 
    session_id : str
    trace_id : str