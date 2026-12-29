from typing import Annotated, Literal

from pydantic import BaseModel, Field, SecretStr, StrictBool, StringConstraints, model_validator


Username = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True,
                                           min_length=3, max_length=48, pattern=r"^[a-zA-Z0-9_.-]+$")]
Password = Annotated[SecretStr, Field(min_length=12, max_length=128)]


class Login(BaseModel, extra="forbid"):
    username: Username
    password: SecretStr = Field(min_length=1, max_length=128)


class NewAccount(Login):
    password: Password


class ChangePassword(BaseModel, extra="forbid"):
    current: SecretStr = Field(min_length=1, max_length=128)
    password: Password


class AccountChange(BaseModel, extra="forbid"):
    enabled: StrictBool | None = None
    password: Password | None = None

    @model_validator(mode="after")
    def has_change(self):
        if self.enabled is None and self.password is None:
            raise ValueError("请提供账号状态或新密码")
        return self


class Membership(BaseModel, extra="forbid"):
    username: Username
    role: Literal["owner", "editor", "viewer"]
