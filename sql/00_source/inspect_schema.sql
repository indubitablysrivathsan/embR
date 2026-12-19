-- name: source_tables
-- description: tables in the attached source database
SELECT table_name, table_type
FROM information_schema.tables
WHERE table_catalog = '{{src}}'
ORDER BY table_name;

-- name: source_columns
-- description: every column of every source table (schema is inspected, never assumed)
SELECT table_name, ordinal_position, column_name, data_type
FROM information_schema.columns
WHERE table_catalog = '{{src}}'
ORDER BY table_name, ordinal_position;
