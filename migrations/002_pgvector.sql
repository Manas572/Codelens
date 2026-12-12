CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS code_chunks (
    id UUID PRIMARY KEY,
    repo_id UUID NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    language TEXT NOT NULL,
    symbol_name TEXT NOT NULL,
    parent TEXT NOT NULL DEFAULT '',
    qualified_name TEXT NOT NULL,
    node_type TEXT NOT NULL,
    start_line INT NOT NULL,
    end_line INT NOT NULL,
    content TEXT NOT NULL,
    embedding vector(768) NOT NULL,
    fts tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(file_path, '') || ' ' || coalesce(qualified_name, '')), 'A') ||
        setweight(to_tsvector('english', coalesce(content, '')), 'B')
    ) STORED
);

CREATE INDEX IF NOT EXISTS idx_code_chunks_repo ON code_chunks (repo_id);
CREATE INDEX IF NOT EXISTS idx_code_chunks_repo_file ON code_chunks (repo_id, file_path);
CREATE INDEX IF NOT EXISTS idx_code_chunks_fts ON code_chunks USING GIN (fts);
CREATE INDEX IF NOT EXISTS idx_code_chunks_embedding ON code_chunks USING hnsw (embedding vector_cosine_ops);