-- MEX4 at ~1 GB scale:
--  * FTS5 becomes an external-content index over doc_chunks, so chunk text is stored once
--    (the 003 table kept a second copy of every chunk).
--  * document_sets records how many files an ingest expects, so a set that is still
--    indexing can report progress and be searched while it is built.

ALTER TABLE document_sets ADD COLUMN expected_files INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_doc_chunks_set ON doc_chunks(set_id);

DROP TABLE IF EXISTS doc_fts;

CREATE VIRTUAL TABLE doc_fts USING fts5(
    text,
    content = 'doc_chunks',
    content_rowid = 'id',
    tokenize = 'porter unicode61'
);

-- Re-index anything stored by migration 003.
INSERT INTO doc_fts(doc_fts) VALUES ('rebuild');
