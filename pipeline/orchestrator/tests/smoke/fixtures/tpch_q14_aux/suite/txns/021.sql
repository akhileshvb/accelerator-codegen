INSERT INTO part (p_partkey, p_name, p_mfgr, p_brand, p_type, p_size, p_container, p_retailprice, p_comment)
SELECT
    (SELECT max(p_partkey) + 1 FROM part) AS p_partkey,
    p_name,
    p_mfgr,
    p_brand,
    'PROMO BURNISHED NICKEL' AS p_type,
    p_size,
    p_container,
    p_retailprice,
    'v14-new' AS p_comment
FROM part WHERE p_comment = 'v14-promo';
INSERT INTO lineitem (l_orderkey, l_partkey, l_suppkey, l_linenumber, l_quantity, l_extendedprice, l_discount, l_tax, l_returnflag, l_linestatus, l_shipdate, l_commitdate, l_receiptdate, l_shipinstruct, l_shipmode, l_comment)
SELECT
    l_orderkey,
    (SELECT p_partkey FROM part WHERE p_comment = 'v14-new') AS l_partkey,
    l_suppkey,
    l_linenumber,
    l_quantity,
    l_extendedprice + 230.00 AS l_extendedprice,
    l_discount,
    l_tax,
    l_returnflag,
    l_linestatus,
    l_shipdate,
    l_commitdate,
    l_receiptdate,
    l_shipinstruct,
    l_shipmode,
    'v14-new-line' AS l_comment
FROM lineitem WHERE l_comment IN ('v14-base-2', 'v14-base-4');
