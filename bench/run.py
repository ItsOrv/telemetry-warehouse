"""Load the same rows into both schemas and time the queries they serve.

Every query is run against a warm buffer pool, repeated, and reported as a
