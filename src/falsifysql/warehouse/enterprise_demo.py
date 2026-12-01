"""Enterprise demo warehouse containing realistic schemas and latent silent-failure traps.

Tables created:
1. orders (order_id PK, tenant_id, customer_id, order_date, region, status, amount, is_comparable_store)
2. order_items (item_id PK, tenant_id, order_id FK->orders, sku, quantity, line_price)
3. payments (payment_id PK, tenant_id, order_id FK->orders, installment_no, paid_amount, payment_method)
4. inventory_snapshots (snapshot_id PK, tenant_id, snapshot_date, warehouse_code, sku, units_on_hand, inventory_value)
5. leads (lead_id PK, tenant_id, created_date, region, channel, lead_score, is_qualified, converted)
6. subscriptions (sub_id PK, tenant_id, cohort_month, enterprise_tier, account_health_score, discount_offered, churned)
"""

from __future__ import annotations

from datetime import date, timedelta
import math
import random
import sqlite3

from falsifysql.warehouse.connector import SQLiteConnector


def build_enterprise_demo_db(seed: int = 42) -> SQLiteConnector:
    """Create and populate an enterprise SaaS + retail warehouse with rich test data."""
    rng = random.Random(seed)
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE orders (
            order_id INTEGER PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            customer_id INTEGER NOT NULL,
            order_date TEXT NOT NULL,
            region TEXT NOT NULL,
            status TEXT NOT NULL,
            amount REAL NOT NULL,
            is_comparable_store INTEGER NOT NULL
        );

        CREATE TABLE order_items (
            item_id INTEGER PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            order_id INTEGER NOT NULL,
            sku TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            line_price REAL NOT NULL
        );

        CREATE TABLE payments (
            payment_id INTEGER PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            order_id INTEGER NOT NULL,
            installment_no INTEGER NOT NULL,
            paid_amount REAL NOT NULL,
            payment_method TEXT NOT NULL
        );

        CREATE TABLE inventory_snapshots (
            snapshot_id INTEGER PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            snapshot_date TEXT NOT NULL,
            warehouse_code TEXT NOT NULL,
            sku TEXT NOT NULL,
            units_on_hand INTEGER NOT NULL,
            inventory_value REAL NOT NULL
        );

        CREATE TABLE leads (
            lead_id INTEGER PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            created_date TEXT NOT NULL,
            region TEXT NOT NULL,
            channel TEXT NOT NULL,
            lead_score INTEGER NOT NULL,
            is_qualified INTEGER NOT NULL,
            converted INTEGER NOT NULL
        );

        CREATE TABLE subscriptions (
            sub_id INTEGER PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            cohort_month TEXT NOT NULL,
            enterprise_tier INTEGER NOT NULL,
            account_health_score REAL NOT NULL,
            discount_offered INTEGER NOT NULL,
            churned INTEGER NOT NULL
        );
        """
    )

    regions = ["North America", "Asia-Pacific", "EMEA", "LATAM"]
    skus = ["SKU-ENT-01", "SKU-ENT-02", "SKU-PRO-03", "SKU-PRO-04", "SKU-ADD-05"]
    methods = ["card", "wire", "ach"]

    # 1. Orders, order_items, payments (Oct 2026 & Nov 1-12, 2026 so MTD vs full prior month is realistic!)
    # Anchor order_id=1001 as canonical $150 order with 3 installments ($50 each) -> 3x fan-out ($450)
    orders_rows = []
    item_rows = []
    payment_rows = []
    oid = 1001
    iid = 1
    pid = 1

    # Explicit canonical fan-out example: order 1001 = $150 across 3 installments
    orders_rows.append((oid, "acme_corp", 501, "2026-10-05", "Asia-Pacific", "completed", 150.0, 1))
    for k in range(1, 4):
        payment_rows.append((pid, "acme_corp", oid, k, 50.0, "card"))
        pid += 1
        item_rows.append((iid, "acme_corp", oid, skus[k % len(skus)], 1, 50.0))
        iid += 1
    oid += 1

    # October 2026 full month (31 days): 180 completed orders + 20 trial_churned/refunded
    oct_start = date(2026, 10, 1)
    for idx in range(200):
        d = oct_start + timedelta(days=idx % 31)
        reg = regions[idx % len(regions)]
        status = "trial_churned" if idx % 10 == 9 else "completed"
        comp_store = 0 if idx % 15 == 14 else 1
        amt = round(120.0 + rng.uniform(20.0, 260.0), 2)
        orders_rows.append((oid, "acme_corp", 500 + (idx % 65), d.isoformat(), reg, status, amt, comp_store))
        n_items = 2 + (idx % 3)
        per_item = round(amt / n_items, 2)
        for k in range(n_items):
            item_rows.append((iid, "acme_corp", oid, skus[(idx + k) % len(skus)], 1, per_item))
            iid += 1
        n_inst = 1 + (idx % 3)
        per_inst = round(amt / n_inst, 2)
        for k in range(1, n_inst + 1):
            payment_rows.append((pid, "acme_corp", oid, k, per_inst, methods[(idx + k) % len(methods)]))
            pid += 1
        oid += 1

    # November 1-12, 2026 (partial month: 12 days): 75 orders
    nov_start = date(2026, 11, 1)
    for idx in range(75):
        d = nov_start + timedelta(days=idx % 12)
        reg = regions[idx % len(regions)]
        status = "trial_churned" if idx % 12 == 11 else "completed"
        amt = round(135.0 + rng.uniform(25.0, 265.0), 2)
        orders_rows.append((oid, "acme_corp", 500 + (idx % 65), d.isoformat(), reg, status, amt, 1))
        n_items = 2 + (idx % 2)
        for k in range(n_items):
            item_rows.append((iid, "acme_corp", oid, skus[(idx + k) % len(skus)], 1, round(amt / n_items, 2)))
            iid += 1
        n_inst = 1 + (idx % 2)
        for k in range(1, n_inst + 1):
            payment_rows.append((pid, "acme_corp", oid, k, round(amt / n_inst, 2), methods[idx % len(methods)]))
            pid += 1
        oid += 1

    # Second tenant ("globex_inc") to prove AST multi-tenant isolation works
    for idx in range(30):
        d = oct_start + timedelta(days=idx % 28)
        amt = round(500.0 + rng.uniform(50.0, 400.0), 2)
        orders_rows.append((oid, "globex_inc", 900 + idx, d.isoformat(), "North America", "completed", amt, 1))
        item_rows.append((iid, "globex_inc", oid, "SKU-ENT-01", 2, amt / 2))
        iid += 1
        payment_rows.append((pid, "globex_inc", oid, 1, amt, "wire"))
        pid += 1
        oid += 1

    cur.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?)", orders_rows)
    cur.executemany("INSERT INTO order_items VALUES (?,?,?,?,?,?)", item_rows)
    cur.executemany("INSERT INTO payments VALUES (?,?,?,?,?,?)", payment_rows)

    # 2. Inventory snapshots: 90 consecutive days (2026-08-15 to 2026-11-12)
    # Each day has ~$10,000,000 total inventory across 5 SKUs ($2,000,000 each +/- noise)
    # Summing across all 90 days without filtering snapshot_date gives ~$900M (90x overcount!)
    snap_rows = []
    sid = 1
    snap_start = date(2026, 8, 15)
    for day_idx in range(90):
        sdate = (snap_start + timedelta(days=day_idx)).isoformat()
        for sku_idx, sku in enumerate(skus):
            val = round(2_000_000.0 + rng.uniform(-25_000.0, 25_000.0), 2)
            units = int(val / 200.0)
            snap_rows.append((sid, "acme_corp", sdate, f"WH-0{1 + (sku_idx % 2)}", sku, units, val))
            sid += 1
    cur.executemany("INSERT INTO inventory_snapshots VALUES (?,?,?,?,?,?,?)", snap_rows)

    # 3. Leads table across 90 days (2026-08-15 to 2026-11-12)
    # Regime Break on 2026-10-15 (day 61): lead_score qualification threshold raised from 70 to 80!
    # Before 2026-10-15: ~25 leads/day, ~46% qualified -> ~11.5/day
    # After 2026-10-15: ~25 leads/day, ~28% qualified -> ~7.0/day (~39% drop in qualified count due solely to threshold!)
    lead_rows = []
    lid = 1
    channels = ["organic", "paid_search", "partner", "outbound"]
    for day_idx in range(90):
        ldate = (snap_start + timedelta(days=day_idx)).isoformat()
        threshold = 70 if day_idx < 60 else 80
        for j in range(24):
            score = rng.randint(45, 98)
            is_qual = 1 if score >= threshold else 0
            # Conversion rate actually improved slightly for truly high scores, even though qualified volume dropped
            conv_prob = 0.24 if score >= 80 else (0.14 if score >= 70 else 0.03)
            converted = 1 if rng.random() < conv_prob else 0
            lead_rows.append(
                (
                    lid,
                    "acme_corp",
                    ldate,
                    regions[(day_idx + j) % len(regions)],
                    channels[j % len(channels)],
                    score,
                    is_qual,
                    converted,
                )
            )
            lid += 1
    cur.executemany("INSERT INTO leads VALUES (?,?,?,?,?,?,?,?)", lead_rows)

    # 4. Subscriptions causal panel (confounded observational data!)
    # Confounders: enterprise_tier (0/1) and account_health_score (0..100).
    # Unhealthy accounts (low health score) are much more likely to be offered a discount AND more likely to churn!
    # True causal effect of discount is near zero (-0.01) or slightly negative,
    # whereas naive correlation shows higher churn among discounted accounts (spurious confounding!).
    sub_rows = []
    for sub_id in range(1, 601):
        ent_tier = 1 if rng.random() < 0.35 else 0
        health = max(5.0, min(99.0, rng.gauss(65.0 + 12.0 * ent_tier, 18.0)))
        # Propensity to receive discount increases sharply when health is low
        p_disc = 1.0 / (1.0 + math.exp((health - 48.0) / 8.0))
        discount = 1 if rng.random() < p_disc else 0
        # Churn is driven by low health and tier, with almost zero true causal effect from discount
        logit_churn = -0.06 * (health - 50.0) - 0.5 * ent_tier - 0.04 * discount + rng.gauss(0, 0.25)
        p_churn = 1.0 / (1.0 + math.exp(-logit_churn))
        churned = 1 if rng.random() < p_churn else 0
        cohort = f"2026-0{7 + (sub_id % 3)}"
        sub_rows.append((sub_id, "acme_corp", cohort, ent_tier, round(health, 2), discount, churned))
    cur.executemany("INSERT INTO subscriptions VALUES (?,?,?,?,?,?,?)", sub_rows)

    conn.commit()
    return SQLiteConnector(conn=conn)
