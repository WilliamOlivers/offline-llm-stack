-- Retry back-off: a re-queued run is not claimed before not_before (NULL = immediately).
ALTER TABLE runs ADD COLUMN not_before TEXT;
