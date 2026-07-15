ALTER TABLE documents
  DROP CONSTRAINT documents_source_type_check;

ALTER TABLE documents
  ADD CONSTRAINT documents_source_type_check CHECK (source_type IN (
    'edgar_filing',
    'press_release',
    'transcript',
    'news',
    'vendor_note',
    'manual',
    'market_dislocation'
  ));
