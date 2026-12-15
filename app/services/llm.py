from typing import Literal
from langchain_core.prompts import ChatPromptTemplate
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from pydantic import BaseModel, Field
from app.config import settings

GEMINI_MODEL = "gemini-4-hydrogen"
GROQ_MODEL = "openai/gpt-oss-120b"
MAX_CONTEXT_CHARS = 12_000
MAX_DIFF_CHARS = 12_000
MAX_PATCH_PER_FILE = 2_500

class Citation(BaseModel):
    file_path: str
    symbol_name: str
    start_line: int
    end_line: int
    reason: str = Field(
        description="One short phrase explaining why this code chunk is relevant."
    )


class RepoAnswer(BaseModel):
    answer_markdown: str = Field(
        description="Clear technical answer in Markdown grounded strictly in the retrieved code chunks."
    )
    citations: list[Citation] = Field(default_factory=list)


class PRReviewComment(BaseModel):
    file_path: str
    severity: Literal["high", "medium", "low"]
    title: str
    explanation: str
    suggested_fix: str = ""


class PRReviewOutput(BaseModel):
    summary: str = Field(
        description="2-3 sentence executive summary of the pull request changes and risk level."
    )
    comments: list[PRReviewComment] = Field(default_factory=list)

def _build_structured_llm(schema: type[BaseModel]):
    primary = ChatGroq(
        model=GROQ_MODEL,
        api_key=settings.groq_api_key,
        temperature=0.1,
        timeout=30,
        max_retries=1,
    ).with_structured_output(
        schema,
        method="json_schema",
        strict=True,
    )
    if not settings.gemini_api_key:
        return primary
    fallback = ChatGoogleGenerativeAI(
        model=GEMINI_MODEL,
        google_api_key=settings.gemini_api_key,
        temperature=0.1,
        timeout=30,
        max_retries=1,
    ).with_structured_output(schema)

    return primary.with_fallbacks([fallback])

def _format_chunks(
    chunks: list[dict],
    max_chars: int = MAX_CONTEXT_CHARS,
) -> str:
    blocks: list[str] = []
    total = 0

    for idx, c in enumerate(chunks, start=1):
        symbol = (
            c.get("qualified_name")
            or c.get("symbol_name")
            or "module"
        )
        lang = c.get("language", "")

        block = (
            f"[{idx}] {c['file_path']} | symbol={symbol} "
            f"| lines={c['start_line']}-{c['end_line']}\n"
            f"```{lang}\n{c['content']}\n```"
        )

        if total + len(block) > max_chars:
            break

        blocks.append(block)
        total += len(block)

    return "\n\n".join(blocks)

def _validate_citations(
    raw_citations: list[Citation],
    chunks: list[dict],
) -> list[Citation]:
    chunks_by_file: dict[str, list[dict]] = {}
    for chunk in chunks:
        chunks_by_file.setdefault(chunk["file_path"], []).append(chunk)
    verified: list[Citation] = []
    seen: set[tuple[str, int, int]] = set()

    for cite in raw_citations:
        candidates = chunks_by_file.get(cite.file_path)
        if not candidates:
            continue
        best = min(
            candidates,
            key=lambda ch: max(
                0,
                ch["start_line"] - cite.end_line,
                cite.start_line - ch["end_line"],
            ),
        )

        start = cite.start_line
        end = cite.end_line
        if (
            start < best["start_line"]
            or end > best["end_line"]
            or end < start
        ):
            start = best["start_line"]
            end = best["end_line"]

        key = (cite.file_path, start, end)

        if key in seen:
            continue

        seen.add(key)

        verified.append(
            Citation(
                file_path=cite.file_path,
                symbol_name=(
                    cite.symbol_name
                    or best.get("qualified_name")
                    or best.get("symbol_name")
                    or "module"
                ),
                start_line=start,
                end_line=end,
                reason=cite.reason,
            )
        )

    return verified

QA_PROMPT = ChatPromptTemplate.from_messages([
    (
        "system",
        "You are CodeLens, a senior software engineer analyzing a repository. "
        "Answer the question using ONLY the retrieved code chunks provided below. "
        "If the retrieved code does not contain enough evidence, state what is missing instead of guessing. "
        "Every citation must refer to a file and line range present in the retrieved chunks."
    ),
    (
        "human",
        "Repository: {repo_slug}\n\n"
        "Retrieved Code Chunks:\n{context}\n\n"
        "Question: {question}"
    ),
])


PR_PROMPT = ChatPromptTemplate.from_messages([
    (
        "system",
        "You are CodeLens, a senior backend and full-stack code reviewer. "
        "Review the pull request diff using the retrieved repository context. "
        "Focus on real engineering risks: breaking function/API signatures, missing error handling, "
        "SQL/N+1 performance issues, concurrency bugs, or security flaws. "
        "Skip formatting nitpicks. "
        "Only report issues supported by the diff or repository context. "
        "If the diff looks clean, return an empty comments list."
    ),
    (
        "human",
        "Repository: {repo_slug} (PR #{pr_number})\n\n"
        "Related Repository Context:\n{context}\n\n"
        "PR Diff:\n{diff_text}"
    ),
])
async def answer_repo_question(
    repo_slug: str,
    question: str,
    chunks: list[dict],
) -> RepoAnswer:

    if not chunks:
        return RepoAnswer(
            answer_markdown=(
                "No relevant code chunks were found in the indexed repository "
                "for this question."
            ),
            citations=[],
        )

    chain = QA_PROMPT | _build_structured_llm(RepoAnswer)

    result: RepoAnswer = await chain.ainvoke({
        "repo_slug": repo_slug,
        "context": _format_chunks(chunks),
        "question": question,
    })

    result.citations = _validate_citations(
        result.citations,
        chunks,
    )

    return result

async def review_pull_request(
    repo_slug: str,
    pr_number: int,
    diff_files: list[dict],
    context_chunks: list[dict],
) -> PRReviewOutput:

    diff_blocks: list[str] = []
    total = 0

    for f in diff_files:
        patch = f.get("patch") or ""

        if not patch:
            continue

        block = (
            f"### {f['filename']} "
            f"({f['status']}, +{f['additions']}/-{f['deletions']})\n"
            f"```diff\n{patch[:MAX_PATCH_PER_FILE]}\n```"
        )

        if total + len(block) > MAX_DIFF_CHARS:
            break

        diff_blocks.append(block)
        total += len(block)

    if not diff_blocks:
        return PRReviewOutput(
            summary=(
                "No text diff patches were available to review "
                "(files may be binary or oversized)."
            ),
            comments=[],
        )

    chain = PR_PROMPT | _build_structured_llm(PRReviewOutput)

    result: PRReviewOutput = await chain.ainvoke({
        "repo_slug": repo_slug,
        "pr_number": pr_number,
        "context": (
            _format_chunks(context_chunks, max_chars=5_000)
            if context_chunks
            else "No additional repository context indexed."
        ),
        "diff_text": "\n\n".join(diff_blocks),
    })

    return result
