INSERT INTO part (p_partkey, p_name, p_mfgr, p_brand, p_type, p_size, p_container, p_retailprice, p_comment)
SELECT
    (SELECT max(p_partkey) + 1 FROM part) AS p_partkey,
    p_name,
    p_mfgr,
    p_brand,
    'STANDARD BRUSHED COPPER' AS p_type,
    p_size,
    p_container,
    p_retailprice,
    'v14-new' AS p_comment
FROM part WHERE p_comment = 'v14-regular';

INSERT INTO lineitem (l_orderkey, l_partkey, l_suppkey, l_linenumber, l_quantity, l_extendedprice, l_discount, l_tax, l_returnflag, l_linestatus, l_shipdate, l_commitdate, l_receiptdate, l_shipinstruct, l_shipmode, l_comment)
SELECT
    source.l_orderkey,
    (SELECT p_partkey FROM part WHERE p_comment = 'v14-new') AS l_partkey,
    source.l_suppkey,
    source.l_linenumber + fixture.slot AS l_linenumber,
    source.l_quantity,
    CAST(14000 + fixture.slot * 21.19 AS DECIMAL(15,2)) AS l_extendedprice,
    source.l_discount,
    source.l_tax,
    source.l_returnflag,
    source.l_linestatus,
    fixture.shipdate AS l_shipdate,
    source.l_commitdate,
    source.l_receiptdate,
    source.l_shipinstruct,
    source.l_shipmode,
    'v14-new-line' AS l_comment
FROM (SELECT * FROM lineitem WHERE l_comment = 'v14-base-2') source
CROSS JOIN (VALUES (1, DATE '1994-09-10'), (2, DATE '1995-06-15'),
                   (3, DATE '1995-09-20')) fixture(slot, shipdate);
