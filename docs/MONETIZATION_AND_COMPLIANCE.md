# Open-Core Monetization & Immigration Compliance Guide

## 1. Open-Core vs. Paid Cloud Control Plane

| Capability | Open-Source Core (Apache 2.0) | Starter Cloud (`$29/mo` + `$0.005`/query >5K) | Team Cloud (`$149/mo` + `$0.004`/query >25K) | 48-Hour Design-Partner Audit (`$500–$1,500`) |
| :--- | :---: | :---: | :---: | :---: |
| Local `falsifysql` CLI & `stdio` FastMCP | Yes | Yes | Yes | Yes |
| Gate 1 AST Security, Grain-FD, Snapshot & Enum | Yes | Yes | Yes | Yes |
| SilentSQL-Bench & HuggingFace GRPO Weights | Yes | Yes | Yes | Yes |
| Hosted Streamable HTTP `/mcp` + OAuth | — | Yes | Yes | — |
| GitHub Actions PR Guard | CLI | Automated App | Automated App | — |
| Gate 2 Conformal + PELT + Gate 3 DoWhy Reports | Local | Conformal Alerts | Full + Slack Alerts | Itemized Audit |
| Shared `pgvector` Living Context Store | Local SQLite | — | Multi-Warehouse | Included |

## 2. Stripe Billing Meters Integration

`src/falsifysql/gateway/billing.py` implements `StripeBillingMeter.emit_verified_query(...)` backed by Stripe's Billing Meters API (`stripe.billing.MeterEvent.create`) alongside a local audit ledger.

## 3. F-1 OPT & STEM OPT Compliance Note

Before enabling live paid Stripe payouts or forming a commercial entity under F-1 status:
- **Standard 12-month post-completion OPT** allows self-employment directly related to the degree field (at least 20 hrs/week, reported to DSO within 10 days).
- **24-month STEM OPT extension** strictly prohibits self-employment and requires a bona fide employer-employee relationship with an E-Verify employer and signed Form I-983.
- Always confirm current work-authorization eligibility with Northeastern University's Office of Global Services (OGS) or immigration counsel prior to activating paid billing.
