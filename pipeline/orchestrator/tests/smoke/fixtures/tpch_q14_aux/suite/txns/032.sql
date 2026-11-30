DELETE FROM lineitem WHERE l_comment LIKE 'v14-extreme-%';
UPDATE lineitem SET l_extendedprice = 0.00
WHERE l_comment = 'v14-orphan';
INSERT INTO lineitem (l_orderkey, l_partkey, l_suppkey, l_linenumber, l_quantity, l_extendedprice, l_discount, l_tax, l_returnflag, l_linestatus, l_shipdate, l_commitdate, l_receiptdate, l_shipinstruct, l_shipmode, l_comment)
SELECT
    l_orderkey,
    (SELECT p_partkey FROM part WHERE p_comment = 'v14-regular') AS l_partkey,
    l_suppkey,
    l_linenumber,
    l_quantity,
    100.00 AS l_extendedprice,
    1.00 AS l_discount,
    l_tax,
    l_returnflag,
    l_linestatus,
    l_shipdate,
    l_commitdate,
    l_receiptdate,
    l_shipinstruct,
    l_shipmode,
    'v14-zero-denominator' AS l_comment
FROM lineitem WHERE l_comment = 'v14-orphan';
