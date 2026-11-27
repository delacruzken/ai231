-- MEX4 document sets: files from an uploaded zip, chunked with provenance, keyword-indexed.
-- Only one set is active at a time; the active set answers doc_search / doc_read.

CREATE TABLE IF NOT EXISTS document_sets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL,            -- indexing | ready | failed
    active INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    skipped_json TEXT NOT NULL DEFAULT '[]',
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    set_id TEXT NOT NULL REFERENCES document_sets(id) ON DELETE CASCADE,
    path TEXT NOT NULL,              -- sanitized path inside the zip
    format TEXT NOT NULL,            -- md | txt | csv | pdf | docx | pptx | xlsx
    bytes INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_documents_set ON documents(set_id);

CREATE TABLE IF NOT EXISTS doc_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    set_id TEXT NOT NULL REFERENCES document_sets(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,        -- order within the document
    location TEXT NOT NULL,          -- page N | sheet 'X' rows a-b | slide N | paragraphs a-b | lines a-b
    text TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_doc_chunks_doc ON doc_chunks(document_id, ordinal);

-- Standalone FTS5 table keyed by doc_chunks.id (no triggers to keep in sync).
CREATE VIRTUAL TABLE IF NOT EXISTS doc_fts USING fts5(
    text,
    chunk_id UNINDEXED,
    set_id UNINDEXED,
    tokenize = 'porter unicode61'
);
