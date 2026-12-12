import asyncio
import base64
from dataclasses import dataclass
import httpx
from app.config import settings

SUPPORTED_EXTENSIONS = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".h": "cpp",
    ".go": "go",
}

IGNORED_DIRS = {
    "node_modules", ".git", ".venv", "venv", "__pycache__",
    "dist", "build", ".next", "migrations", "vendor",
}
MAX_FILE_BYTES = 100_000
MAX_FILES_PER_REPO = 120

@dataclass
class RepoFile:
    path: str
    blob_sha: str
    language: str
    size: int

def _headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    return headers

def detect_language(path: str) -> str | None:
    lower = path.lower()
    if lower.endswith((".min.js", ".min.css", ".d.ts")):
        return None
    parts = set(path.split("/")[:-1])
    if parts & IGNORED_DIRS:
        return None
    for ext, lang in SUPPORTED_EXTENSIONS.items():
        if lower.endswith(ext):
            return lang
    return None


async def fetch_repo_tree(owner: str, name: str, branch: str | None = None) -> tuple[str, list[RepoFile]]:
    async with httpx.AsyncClient(headers=_headers(), timeout=20.0) as client:
        if not branch:
            meta = await client.get(f"https://api.github.com/repos/{owner}/{name}")
            meta.raise_for_status()
            branch = meta.json()["default_branch"]

        tree_resp = await client.get(
            f"https://api.github.com/repos/{owner}/{name}/git/trees/{branch}",
            params={"recursive": "1"},
        )
        tree_resp.raise_for_status()
        items = tree_resp.json().get("tree", [])

    files: list[RepoFile] = []
    for item in items:
        if item.get("type") != "blob":
            continue
        size = item.get("size", 0)
        if size == 0 or size > MAX_FILE_BYTES:
            continue
        lang = detect_language(item["path"])
        if not lang:
            continue
        files.append(RepoFile(path=item["path"], blob_sha=item["sha"], language=lang, size=size))
        if len(files) >= MAX_FILES_PER_REPO:
            break

    return branch, files


async def fetch_file_contents(owner: str, name: str, files: list[RepoFile], concurrency: int = 8) -> dict[str, str]:
    sem = asyncio.Semaphore(concurrency)
    results: dict[str, str] = {}

    async with httpx.AsyncClient(headers=_headers(), timeout=20.0) as client:
        async def _get_one(f: RepoFile):
            async with sem:
                resp = await client.get(f"https://api.github.com/repos/{owner}/{name}/git/blobs/{f.blob_sha}")
                resp.raise_for_status()
                data = resp.json()
                if data.get("encoding") == "base64":
                    results[f.path] = base64.b64decode(data["content"]).decode("utf-8", errors="replace")

        await asyncio.gather(*(_get_one(f) for f in files))

    return results


async def fetch_pr_files(owner: str, name: str, pr_number: int) -> list[dict]:
    async with httpx.AsyncClient(headers=_headers(), timeout=20.0) as client:
        resp = await client.get(
            f"https://api.github.com/repos/{owner}/{name}/pulls/{pr_number}/files",
            params={"per_page": 30},
        )
        resp.raise_for_status()
        return [
            {
                "filename": f["filename"],
                "status": f["status"],
                "additions": f["additions"],
                "deletions": f["deletions"],
                "patch": f.get("patch", ""),
            }
            for f in resp.json()
        ]