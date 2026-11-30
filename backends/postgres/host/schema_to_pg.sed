# Workload schema -> the types the PG accelerators read: unpadded text in byte order.
s/\b(VARCHAR|TEXT|STRING)\b([^(A-Za-z0-9_]|$)/VARCHAR COLLATE "C"\2/Ig
s/\b(VAR)?CHAR\([0-9]+\)/VARCHAR COLLATE "C"/Ig
s/\bDOUBLE( PRECISION)?\b/DOUBLE PRECISION/Ig
