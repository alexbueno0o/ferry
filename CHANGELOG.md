# Changelog

## 1.0.0

First public version, a rewrite on Keel of an internal Access to SQL Server migration tool.

- Any SQLAlchemy engine as source or target: Access, SQL Server, PostgreSQL, MySQL, SQLite and Oracle.
- Capture of tables, columns, keys, relations and indexes, keeping ids and corrections between captures.
- Health check of structure and data, with fixes and the findings Ferry handles by itself.
- Plans that create the tables or map onto an existing model, with automatic matching and risks per column.
- Load order with cycles, runs in the background with live progress, and a portable package for the command line.
