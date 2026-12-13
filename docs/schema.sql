-- DocIntel PostgreSQL schema (generated from app/models.py with DOCINTEL_PGVECTOR=true)
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE documents (
	id VARCHAR(36) NOT NULL, 
	filename VARCHAR(512) NOT NULL, 
	file_type VARCHAR(16) NOT NULL, 
	mime_type VARCHAR(128) NOT NULL, 
	size_bytes INTEGER NOT NULL, 
	sha256 VARCHAR(64) NOT NULL, 
	storage_path VARCHAR(1024) NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	stage VARCHAR(64), 
	progress FLOAT NOT NULL, 
	error_message TEXT, 
	attempts INTEGER NOT NULL, 
	job_id VARCHAR(64), 
	page_count INTEGER, 
	text_method VARCHAR(32), 
	ocr_confidence FLOAT, 
	processing_ms INTEGER, 
	meta JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id)
);

CREATE INDEX ix_documents_status ON documents (status);
CREATE INDEX ix_documents_created_at ON documents (created_at);
CREATE INDEX ix_documents_file_type ON documents (file_type);
CREATE INDEX ix_documents_sha256 ON documents (sha256);

CREATE TABLE extraction_profiles (
	id VARCHAR(36) NOT NULL, 
	name VARCHAR(128) NOT NULL, 
	description TEXT, 
	optional_fields JSON NOT NULL, 
	custom_fields JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (name)
);


CREATE TABLE document_pages (
	id SERIAL NOT NULL, 
	document_id VARCHAR(36) NOT NULL, 
	page_no INTEGER NOT NULL, 
	label VARCHAR(255), 
	method VARCHAR(16) NOT NULL, 
	ocr_confidence FLOAT, 
	text TEXT NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX ux_page_doc_no ON document_pages (document_id, page_no);
CREATE INDEX ix_document_pages_document_id ON document_pages (document_id);

CREATE TABLE invoices (
	id VARCHAR(36) NOT NULL, 
	document_id VARCHAR(36) NOT NULL, 
	position INTEGER NOT NULL, 
	source_ref VARCHAR(255), 
	page_from INTEGER, 
	page_to INTEGER, 
	invoice_number VARCHAR(128), 
	invoice_number_norm VARCHAR(128), 
	invoice_date DATE, 
	supplier_name VARCHAR(512), 
	customer_name VARCHAR(512), 
	subtotal NUMERIC(18, 4), 
	tax NUMERIC(18, 4), 
	total NUMERIC(18, 4), 
	currency VARCHAR(8), 
	confidence JSON NOT NULL, 
	evidence JSON NOT NULL, 
	extractor VARCHAR(32) NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	review_reasons JSON NOT NULL, 
	extraction_notes JSON NOT NULL, 
	extra_fields JSON NOT NULL, 
	raw_extraction JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE CASCADE
);

CREATE INDEX ix_invoice_number_supplier ON invoices (invoice_number_norm, supplier_name);
CREATE INDEX ix_invoices_invoice_date ON invoices (invoice_date);
CREATE INDEX ix_invoices_currency ON invoices (currency);
CREATE INDEX ix_invoices_supplier_name ON invoices (supplier_name);
CREATE INDEX ix_invoices_status ON invoices (status);
CREATE INDEX ix_invoices_invoice_number_norm ON invoices (invoice_number_norm);
CREATE INDEX ix_invoices_total ON invoices (total);
CREATE INDEX ix_invoices_document_id ON invoices (document_id);

CREATE TABLE processing_events (
	id SERIAL NOT NULL, 
	document_id VARCHAR(36) NOT NULL, 
	stage VARCHAR(64) NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	message TEXT, 
	duration_ms INTEGER, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE CASCADE
);

CREATE INDEX ix_processing_events_document_id ON processing_events (document_id);

CREATE TABLE chunks (
	id SERIAL NOT NULL, 
	document_id VARCHAR(36) NOT NULL, 
	invoice_id VARCHAR(36), 
	page_no INTEGER, 
	text TEXT NOT NULL, 
	embedding VECTOR(384), 
	PRIMARY KEY (id), 
	FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE CASCADE, 
	FOREIGN KEY(invoice_id) REFERENCES invoices (id) ON DELETE SET NULL
);

CREATE INDEX ix_chunks_invoice_id ON chunks (invoice_id);
CREATE INDEX ix_chunks_document_id ON chunks (document_id);

CREATE TABLE corrections (
	id SERIAL NOT NULL, 
	invoice_id VARCHAR(36) NOT NULL, 
	field VARCHAR(64) NOT NULL, 
	old_value TEXT, 
	new_value TEXT, 
	corrected_by VARCHAR(128) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(invoice_id) REFERENCES invoices (id) ON DELETE CASCADE
);

CREATE INDEX ix_corrections_invoice_id ON corrections (invoice_id);

CREATE TABLE line_items (
	id SERIAL NOT NULL, 
	invoice_id VARCHAR(36) NOT NULL, 
	position INTEGER NOT NULL, 
	description TEXT, 
	quantity NUMERIC(18, 4), 
	unit_price NUMERIC(18, 4), 
	amount NUMERIC(18, 4), 
	PRIMARY KEY (id), 
	FOREIGN KEY(invoice_id) REFERENCES invoices (id) ON DELETE CASCADE
);

CREATE INDEX ix_line_items_invoice_id ON line_items (invoice_id);

CREATE TABLE validation_issues (
	id SERIAL NOT NULL, 
	document_id VARCHAR(36) NOT NULL, 
	invoice_id VARCHAR(36), 
	code VARCHAR(64) NOT NULL, 
	severity VARCHAR(16) NOT NULL, 
	field VARCHAR(64), 
	message TEXT NOT NULL, 
	details JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE CASCADE, 
	FOREIGN KEY(invoice_id) REFERENCES invoices (id) ON DELETE CASCADE
);

CREATE INDEX ix_validation_issues_document_id ON validation_issues (document_id);
CREATE INDEX ix_validation_issues_invoice_id ON validation_issues (invoice_id);
CREATE INDEX ix_validation_issues_code ON validation_issues (code);

-- full-text and vector indexes (created in app/db.py:init_db)
CREATE INDEX IF NOT EXISTS ix_pages_fts ON document_pages USING gin (to_tsvector('simple', coalesce(text, '')));
CREATE INDEX IF NOT EXISTS ix_chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
