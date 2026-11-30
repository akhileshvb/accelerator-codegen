INSERT INTO lineitem (l_orderkey, l_partkey, l_suppkey, l_linenumber, l_quantity, l_extendedprice, l_discount, l_tax, l_returnflag, l_linestatus, l_shipdate, l_commitdate, l_receiptdate, l_shipinstruct, l_shipmode, l_comment)
SELECT
    l_orderkey,
    l_partkey,
    l_suppkey,
    l_linenumber + 20 AS l_linenumber,
    l_quantity,
    l_extendedprice + 42.17 AS l_extendedprice,
    l_discount,
    l_tax,
    l_returnflag,
    l_linestatus,
    l_shipdate + INTERVAL '1 day' AS l_shipdate,
    l_commitdate,
    l_receiptdate,
    l_shipinstruct,
    l_shipmode,
    'v14-batch-line' AS l_comment
FROM lineitem
WHERE l_comment NOT LIKE 'v14-%'
  AND l_shipdate >= DATE '1995-03-01' AND l_shipdate < DATE '1995-10-01'
  AND EXISTS (SELECT 1 FROM part WHERE p_partkey = l_partkey)
ORDER BY l_shipdate, l_orderkey, l_linenumber LIMIT 24;
