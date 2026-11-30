UPDATE lineitem SET l_discount = CASE WHEN l_discount < 0.05 THEN 0.08 ELSE 0.02 END
WHERE (l_orderkey, l_linenumber) IN (
    SELECT l_orderkey, l_linenumber FROM lineitem JOIN part ON l_partkey = p_partkey
    WHERE l_shipdate >= DATE '1995-03-01' AND l_shipdate < DATE '1995-04-01'
      AND l_comment NOT LIKE 'v14-%'
    ORDER BY l_orderkey, l_linenumber LIMIT 20
);
