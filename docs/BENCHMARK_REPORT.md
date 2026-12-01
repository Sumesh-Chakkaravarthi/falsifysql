# SilentSQL-Bench v0.2 Benchmark Report

## Methodology

**SilentSQL-Bench** evaluates whether an analytics control plane eliminates silent wrong-result queries across 260 adversarial enterprise SQL tasks plus 20 clean control queries:

- **Fan-Out & Chasm Traps (60 tasks):** `orders` joined to `payments` (`1:N`) or `order_items` (`1:N`) with `SUM(o.amount)`.
- **Snapshot-Sum Traps (45 tasks):** Unpinned `SUM(inventory_value)` across 90 daily partitions (`inventory_snapshots`).
- **Partial-Period Comparison Bias (40 tasks):** Month-to-date (5–14 days) vs full prior month (31 days).
- **Fabricated Filter Literals (45 tasks):** `'APAC'`, `'NA'`, case mismatches, and dropped `status = 'completed'` exclusions.
- **Regime & Causal Traps (35 tasks):** Mid-quarter `lead_score` 70 → 80 cutoff break + confounded `discount_offered` vs `churned` causal questions.
- **Security & Calibrated Abstention (35 tasks):** Multi-statement SQL injections, blocked UDFs, and unanswerable schema requests (`NPS`, `COGS`, `salary`).

## Verified Results

| Metric | Raw Unguarded SQL | Gate 1 Detection Only | FalsifySQL Full Control Plane |
| :--- | :---: | :---: | :---: |
| **Business Truth Rate (BTR)** | `0.0%` | `80.0%` | **`100.0%` (260/260)** |
| **False Success Rate (FSR)** | `93.08%` | `20.0%` | **`0.0%` (0/260)** |
| **Clean Control Pass Rate (n=20)** | `100.0%` | `100.0%` | **`100.0%` (20/20)** |
| **P50 / P95 Verification Latency** | — | — | **`8.59 ms` / `91.77 ms`** |
