INSERT INTO orders (o_orderkey, o_custkey, o_orderstatus, o_totalprice, o_orderdate, o_orderpriority, o_clerk, o_shippriority, o_comment)
SELECT
    (SELECT max(o_orderkey) + 1 FROM orders) AS o_orderkey,
    o_custkey,
    'O' AS o_orderstatus,
    26340.50 AS o_totalprice,
    DATE '1995-08-25' AS o_orderdate,
    o_orderpriority,
    o_clerk,
    o_shippriority,
    'v14-new-order' AS o_comment
FROM orders ORDER BY o_orderkey LIMIT 1;

INSERT INTO lineitem (l_orderkey, l_partkey, l_suppkey, l_linenumber, l_quantity, l_extendedprice, l_discount, l_tax, l_returnflag, l_linestatus, l_shipdate, l_commitdate, l_receiptdate, l_shipinstruct, l_shipmode, l_comment)
SELECT
    (SELECT o_orderkey FROM orders WHERE o_comment = 'v14-new-order') AS l_orderkey,
    CASE WHEN fixture.slot = 2
        THEN (SELECT p_partkey FROM part WHERE p_comment = 'v14-regular')
        ELSE (SELECT p_partkey FROM part WHERE p_comment = 'v14-promo')
    END AS l_partkey,
    source.l_suppkey,
    fixture.slot AS l_linenumber,
    source.l_quantity,
    CAST(8000 + fixture.slot * 390.25 AS DECIMAL(15,2)) AS l_extendedprice,
    0.05 AS l_discount,
    source.l_tax,
    source.l_returnflag,
    source.l_linestatus,
    fixture.shipdate AS l_shipdate,
    fixture.shipdate - INTERVAL '1 day' AS l_commitdate,
    fixture.shipdate + INTERVAL '2 days' AS l_receiptdate,
    source.l_shipinstruct,
    source.l_shipmode,
    'v14-new-order-line' AS l_comment
FROM (SELECT * FROM lineitem WHERE l_comment = 'v14-base-1') source
CROSS JOIN (VALUES (1, DATE '1995-08-31'), (2, DATE '1995-09-01'),
                   (3, DATE '1995-09-30')) fixture(slot, shipdate);
