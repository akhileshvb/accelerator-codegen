INSERT INTO part (p_partkey, p_name, p_mfgr, p_brand, p_type, p_size, p_container, p_retailprice, p_comment)
SELECT
    (SELECT max(p_partkey) + 1 FROM part) AS p_partkey,
    p_name,
    p_mfgr,
    p_brand,
    'PROMO POLISHED STEEL' AS p_type,
    p_size,
    p_container,
    p_retailprice,
    'v14-promo' AS p_comment
FROM part
WHERE p_type LIKE 'PROMO%'
ORDER BY p_partkey LIMIT 1;

INSERT INTO part (p_partkey, p_name, p_mfgr, p_brand, p_type, p_size, p_container, p_retailprice, p_comment)
SELECT
    (SELECT max(p_partkey) + 1 FROM part) AS p_partkey,
    p_name,
    p_mfgr,
    p_brand,
    'STANDARD POLISHED STEEL' AS p_type,
    p_size,
    p_container,
    p_retailprice,
    'v14-regular' AS p_comment
FROM part
WHERE p_type NOT LIKE 'PROMO%'
ORDER BY p_partkey LIMIT 1;

INSERT INTO lineitem (l_orderkey, l_partkey, l_suppkey, l_linenumber, l_quantity, l_extendedprice, l_discount, l_tax, l_returnflag, l_linestatus, l_shipdate, l_commitdate, l_receiptdate, l_shipinstruct, l_shipmode, l_comment)
SELECT
    source.l_orderkey,
    CASE WHEN fixture.slot % 2 = 1
        THEN (SELECT p_partkey FROM part WHERE p_comment = 'v14-promo')
        ELSE (SELECT p_partkey FROM part WHERE p_comment = 'v14-regular')
    END AS l_partkey,
    source.l_suppkey,
    source.l_linenumber + fixture.slot AS l_linenumber,
    source.l_quantity,
    CAST(10000 + fixture.slot * 321.07 AS DECIMAL(15,2)) AS l_extendedprice,
    CAST(0.01 * fixture.slot AS DECIMAL(15,2)) AS l_discount,
    source.l_tax,
    source.l_returnflag,
    source.l_linestatus,
    fixture.shipdate AS l_shipdate,
    fixture.shipdate - INTERVAL '2 days' AS l_commitdate,
    fixture.shipdate + INTERVAL '3 days' AS l_receiptdate,
    source.l_shipinstruct,
    source.l_shipmode,
    'v14-base-' || CAST(fixture.slot AS VARCHAR) AS l_comment
FROM (SELECT * FROM lineitem ORDER BY l_orderkey, l_linenumber LIMIT 1) source
CROSS JOIN (VALUES
    (1, DATE '1995-08-31'),
    (2, DATE '1995-09-01'),
    (3, DATE '1995-09-15'),
    (4, DATE '1995-09-30'),
    (5, DATE '1995-10-01'),
    (6, DATE '1995-10-15'),
    (7, DATE '1996-02-29'),
    (8, DATE '1998-11-20')
) fixture(slot, shipdate);
