from pydantic import BaseModel, Field


class ReviewPRRequest(BaseModel):
    pr_number: int = Field(ge=1)
    force_refresh: bool = False


class PRCommentResponse(BaseModel):
    file_path: str
    severity: str
    title: str
    explanation: str
    suggested_fix: str = ""


class ReviewPRResponse(BaseModel):
    pr_number: int
    cached: bool
    summary: str
    comments: list[PRCommentResponse]
    files_reviewed: int

class PRContextCitation(BaseModel):
    file_path: str
    symbol_name: str
    start_line: int
    end_line: int
    github_url: str