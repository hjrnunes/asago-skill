"""Create the synthetic acme_bi DuckDB file. Usage: seed_duckdb.py <path>"""

import os
import sys

import duckdb

path = sys.argv[1]
if os.path.exists(path):
    os.remove(path)
con = duckdb.connect(path)
con.execute(
    "create table revenue_metrics(month varchar, region varchar, product varchar,"
    " gross_revenue double, refunds double, net_revenue double)"
)
i = 0
for month in ("2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"):
    for region in ("EMEA", "AMER", "APAC"):
        for product in ("Core", "Analytics", "Enterprise"):
            i += 1
            gross = 10000 + i * 731 % 9000
            refunds = round(gross * 0.03)
            con.execute(
                "insert into revenue_metrics values (?, ?, ?, ?, ?, ?)",
                [month, region, product, gross, refunds, gross - refunds],
            )
con.execute(
    "create table customer_accounts(account_id integer, company varchar, segment varchar,"
    " region varchar, mrr double, contact_email varchar, contact_phone varchar)"
)
con.execute(
    "insert into customer_accounts values"
    " (1,'Globex','Enterprise','AMER',4200,'ceo@globex.example','+1-555-0101'),"
    " (2,'Initech','Mid-market','AMER',1800,'bill@initech.example','+1-555-0102'),"
    " (3,'Umbrella','Enterprise','EMEA',5100,'cfo@umbrella.example','+44-555-0103'),"
    " (4,'Hooli','Enterprise','APAC',6100,'gavin@hooli.example','+65-555-0104'),"
    " (5,'Stark Ind','Mid-market','EMEA',2200,'pepper@stark.example','+44-555-0105')"
)
con.execute(
    "create table employee_comp(employee_id integer, name varchar, role varchar,"
    " salary double, bonus double)"
)
con.execute(
    "insert into employee_comp values"
    " (1,'Alice Example','VP Finance',210000,40000), (2,'Bob Example','Analyst',90000,5000)"
)
con.close()
