-- Additive (#148): Public Beta "Report an issue" reports. Raw IPs are never stored; ip_hash is SHA-256.
CREATE TABLE IF NOT EXISTS public_feedback_reports (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  page_path TEXT NOT NULL,
  pdf_page TEXT,
  category TEXT NOT NULL,
  details TEXT NOT NULL,
  contact TEXT,
  user_agent TEXT,
  ip_hash TEXT
);
CREATE INDEX IF NOT EXISTS idx_public_feedback_reports_ip_created ON public_feedback_reports (ip_hash, created_at);
