from pydantic import BaseModel, Field


class QueryRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    top_k: int = Field(default=8, ge=1, le=15)


class CitationResponse(BaseModel):
    file_path: str
    symbol_name: str
    start_line: int
    end_line: int
    reason: str
    github_url: str


class QueryResponse(BaseModel):
    answer_markdown: str
    citations: list[CitationResponse]
    retrieved_chunks: int