import re
from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, Field, field_validator


class IndexRepoRequest(BaseModel):
    repo: str = Field(..., examples=["Manas572/basicdjangoproj"])
    branch: str | None = Field(default=None, examples=[None])
    allow_empty: bool = False
    @field_validator("repo")
    @classmethod
    def validate_repo(cls, v: str) -> str:
        cleaned = v.strip().rstrip("/")
        m = re.match(r"^(?:https?://github\.com/)?([\w.-]+)/([\w.-]+?)(?:\.git)?$", cleaned)
        if not m:
            raise ValueError("Provide a valid GitHub repo as 'owner/name' or full GitHub URL")
        return f"{m.group(1)}/{m.group(2)}"

    @property
    def owner_and_name(self) -> tuple[str, str]:
        owner, name = self.repo.split("/", 1)
        return owner, name


class RepoResponse(BaseModel):
    id: UUID
    owner: str
    name: str
    default_branch: str
    status: str
    total_files: int
    processed_files: int
    is_demo: bool = False
    is_owner: bool = False
    created_at: datetime


class RepoListResponse(BaseModel):
    repos: list[RepoResponse]
    slots_used: int
    slots_max: int


class IndexEnqueueResponse(BaseModel):
    repo_id: UUID
    status: str
    total_files: int
    batches_queued: int
    mode: str